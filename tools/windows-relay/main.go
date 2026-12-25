// The Windows side of an easyCC private relay. Only one child, and no public
// listener or RPC. The WSL supervisor owns stdin and all stream identifiers.
package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"
)

const openStream = ^uint32(0)
const block = 32768

var output sync.Mutex

func send(id uint32, data []byte) error {
	output.Lock()
	defer output.Unlock()
	var h [8]byte
	binary.BigEndian.PutUint32(h[:4], id)
	binary.BigEndian.PutUint32(h[4:], uint32(len(data)))
	if _, err := os.Stdout.Write(h[:]); err != nil {
		return err
	}
	if len(data) > 0 {
		_, err := os.Stdout.Write(data)
		return err
	}
	return nil
}

func serve(addr string) {
	streams := make(map[uint32]net.Conn)
	defer func() {
		for _, c := range streams {
			c.Close()
		}
	}()
	var seq uint32
	var h [8]byte
	b := make([]byte, block)
	for {
		if _, err := io.ReadFull(os.Stdin, h[:]); err != nil {
			return
		}
		id, n := binary.BigEndian.Uint32(h[:4]), binary.BigEndian.Uint32(h[4:])
		if id == 0 {
			return
		}
		switch n {
		case openStream:
			if id <= seq || len(streams) >= 512 {
				return
			}
			seq = id
			c, err := net.DialTimeout("tcp4", addr, time.Second)
			if err != nil {
				send(id, nil)
				continue
			}
			streams[id] = c
			go func(id uint32, c net.Conn) {
				defer c.Close()
				buf := make([]byte, block)
				for {
					n, e := c.Read(buf)
					if n > 0 && send(id, buf[:n]) != nil {
						return
					}
					if e != nil {
						send(id, nil)
						return
					}
				}
			}(id, c)
		case 0:
			if c := streams[id]; c != nil {
				delete(streams, id)
				c.Close()
			}
		default:
			if n > block {
				return
			}
			if _, err := io.ReadFull(os.Stdin, b[:n]); err != nil {
				return
			}
			if c := streams[id]; c != nil {
				c.SetWriteDeadline(time.Now().Add(15 * time.Second))
				if _, err := c.Write(b[:n]); err != nil {
					c.Close()
				}
			}
		}
	}
}

func run() bool {
	var n uint32
	if binary.Read(os.Stdin, binary.BigEndian, &n) != nil || n == 0 || n > 2<<20 {
		return false
	}
	raw := make([]byte, n)
	if _, err := io.ReadFull(os.Stdin, raw); err != nil {
		return false
	}
	var input struct {
		Proxies        []json.RawMessage `json:"proxies"`
		Authentication []string          `json:"authentication"`
		DNS            json.RawMessage   `json:"dns"`
	}
	if json.Unmarshal(raw, &input) != nil || len(input.Proxies) != 1 || len(input.Authentication) != 1 || len(input.Authentication[0]) < 24 {
		return false
	}
	var node struct{ Name, Type string }
	if json.Unmarshal(input.Proxies[0], &node) != nil || node.Name != "EASYCC_NODE" {
		return false
	}
	switch node.Type {
	case "anytls", "hysteria2", "hysteria", "tuic", "trojan", "vmess", "vless", "ss", "ssr", "socks5", "http":
	default:
		return false
	}
	exe, err := os.Executable()
	if err != nil {
		return false
	}
	dir, err := os.MkdirTemp("", "easycc-node-")
	if err != nil {
		return false
	}
	defer os.RemoveAll(dir)
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return false
	}
	addr := l.Addr().String()
	port := l.Addr().(*net.TCPAddr).Port
	// The VM gateway only speaks TCP to this inlet. Upstream protocols such
	// as Hysteria2 still own their own UDP sockets.
	inlet := map[string]any{"name": "local", "type": "socks", "listen": "127.0.0.1", "port": port, "udp": false}
	cfg := map[string]any{"listeners": []any{inlet}, "allow-lan": false, "bind-address": "127.0.0.1",
		"mode": "rule", "ipv6": false, "authentication": input.Authentication, "skip-auth-prefixes": []string{},
		"log-level": "warning", "proxies": input.Proxies, "rules": []string{"MATCH,EASYCC_NODE"},
		"tcp-concurrent": true, "tun": map[string]bool{"enable": false}}
	if len(input.DNS) > 0 {
		cfg["dns"] = input.DNS
	}
	config, err := json.Marshal(cfg)
	l.Close()
	if err != nil {
		return false
	}
	cmd := exec.Command(filepath.Join(filepath.Dir(exe), "mihomo.exe"), "-d", dir, "-f", "-")
	cmd.Dir = dir
	cmd.Stdin = bytes.NewReader(config)
	cmd.Stdout, cmd.Stderr = os.Stderr, os.Stderr
	for _, key := range []string{"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PATH"} {
		if v := os.Getenv(key); v != "" {
			cmd.Env = append(cmd.Env, key+"="+v)
		}
	}
	if cmd.Start() != nil {
		return false
	}
	exited := make(chan struct{})
	go func() { cmd.Wait(); close(exited) }()
	defer func() { cmd.Process.Kill(); <-exited }()
	// Require the ephemeral SOCKS credentials before announcing readiness.
	for i := 0; i < 95; i++ {
		select {
		case <-exited:
			return false
		case <-time.After(40 * time.Millisecond):
		}
		c, err := net.DialTimeout("tcp4", addr, 100*time.Millisecond)
		if err != nil {
			continue
		}
		ok := authenticate(c, input.Authentication[0])
		c.Close()
		if !ok {
			return false
		}
		if send(0, []byte("ready")) != nil {
			return false
		}
		done := make(chan struct{})
		go func() { serve(addr); close(done) }()
		select {
		case <-done:
			return true
		case <-exited:
			return false
		}
	}
	return false
}

func authenticate(c net.Conn, auth string) bool {
	parts := bytes.SplitN([]byte(auth), []byte(":"), 2)
	if len(parts) != 2 || len(parts[0]) > 255 || len(parts[1]) > 255 {
		return false
	}
	c.SetDeadline(time.Now().Add(time.Second))
	var reply [2]byte
	if _, err := c.Write([]byte{5, 1, 2}); err != nil {
		return false
	}
	if _, err := io.ReadFull(c, reply[:]); err != nil || reply != [2]byte{5, 2} {
		return false
	}
	login := append([]byte{1, byte(len(parts[0]))}, parts[0]...)
	login = append(login, byte(len(parts[1])))
	login = append(login, parts[1]...)
	if _, err := c.Write(login); err != nil {
		return false
	}
	_, err := io.ReadFull(c, reply[:])
	return err == nil && reply == [2]byte{1, 0}
}
func main() {
	if !run() {
		os.Exit(1)
	}
}
