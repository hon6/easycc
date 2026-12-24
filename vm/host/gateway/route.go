// The only host TCP dial is to the configured first hop. Neither target IPs
// nor DNS names from packets are ever passed to the host dialer.
package main

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

var denied = errors.New("route unavailable")

type config struct {
	IP, Proxy, Relay string
	UDP              bool
}
type route struct {
	config
	hops   []*url.URL
	ctx    context.Context
	cancel context.CancelFunc
	dns    *http.Transport
}

func newRoute(c config) (*route, error) {
	r := &route{config: c}
	hops := []string{c.Proxy}
	if c.Relay != "" {
		hops = append([]string{c.Relay}, hops...)
	}
	for _, raw := range hops {
		u, err := url.Parse(raw)
		if err != nil || u.Hostname() == "" || strings.ContainsAny(u.Host, " \r\n") || u.Path != "" || u.RawQuery != "" || u.Fragment != "" {
			return nil, denied
		}
		if u.Scheme != "socks5" && u.Scheme != "socks5h" && u.Scheme != "http" {
			return nil, denied
		}
		p, err := strconv.ParseUint(u.Port(), 10, 16)
		if err != nil || p == 0 {
			return nil, denied
		}
		r.hops = append(r.hops, u)
	}
	if c.UDP && (len(r.hops) != 1 || r.hops[0].Scheme == "http") {
		return nil, denied
	}
	r.ctx, r.cancel = context.WithCancel(context.Background())
	r.dns = &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return r.dial(ctx, "1.1.1.1:443", false)
	}, ForceAttemptHTTP2: true, IdleConnTimeout: 45 * time.Second, MaxConnsPerHost: 8, TLSHandshakeTimeout: 8 * time.Second}
	return r, nil
}

func (r *route) close() { r.cancel(); r.dns.CloseIdleConnections() }

func (r *route) dial(ctx context.Context, target string, associate bool) (net.Conn, error) {
	if r.ctx.Err() != nil {
		return nil, denied
	}
	d := net.Dialer{Timeout: 8 * time.Second, KeepAlive: 20 * time.Second}
	c, err := d.DialContext(ctx, "tcp", r.hops[0].Host)
	if err != nil {
		return nil, err
	}
	raw := c
	stop := context.AfterFunc(r.ctx, func() { raw.Close() })
	defer stop()
	c.SetDeadline(time.Now().Add(12 * time.Second))
	for i, u := range r.hops {
		addr := target
		if i+1 < len(r.hops) {
			addr = r.hops[i+1].Host
		}
		if u.Scheme == "http" {
			c, err = connectHTTP(c, u, addr)
		} else {
			var relay *net.UDPAddr
			relay, err = connectSOCKS(c, u, addr, associate)
			if err == nil && associate {
				c, err = udpTunnel(c, relay, target)
			}
		}
		if err != nil || r.ctx.Err() != nil {
			c.Close()
			return nil, denied
		}
	}
	c.SetDeadline(time.Time{})
	return c, nil
}

type buffered struct {
	net.Conn
	reader *bufio.Reader
}

func (c *buffered) Read(p []byte) (int, error) { return c.reader.Read(p) }

func connectHTTP(c net.Conn, u *url.URL, addr string) (net.Conn, error) {
	auth := ""
	if u.User != nil {
		pw, _ := u.User.Password()
		auth = "Proxy-Authorization: Basic " + base64.StdEncoding.EncodeToString([]byte(u.User.Username()+":"+pw)) + "\r\n"
	}
	if _, err := io.WriteString(c, "CONNECT "+addr+" HTTP/1.1\r\nHost: "+addr+"\r\n"+auth+"\r\n"); err != nil {
		return c, err
	}
	br := bufio.NewReader(c)
	for i := 0; i < 100; i++ {
		line, err := br.ReadSlice('\n')
		if err != nil {
			return c, err
		}
		if i == 0 {
			f := strings.Fields(string(line))
			if len(f) < 2 || (f[0] != "HTTP/1.1" && f[0] != "HTTP/1.0") || f[1] != "200" {
				return c, denied
			}
		} else if string(line) == "\r\n" {
			return &buffered{c, br}, nil
		}
	}
	return c, denied
}

func address(addr string) ([]byte, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, err
	}
	p, err := strconv.ParseUint(port, 10, 16)
	if err != nil {
		return nil, err
	}
	var b []byte
	if ip := net.ParseIP(host); ip != nil {
		if v := ip.To4(); v != nil {
			b = append([]byte{1}, v...)
		} else {
			b = append([]byte{4}, ip...)
		}
	} else if len(host) > 0 && len(host) <= 255 {
		b = append([]byte{3, byte(len(host))}, host...)
	} else {
		return nil, denied
	}
	return binary.BigEndian.AppendUint16(b, uint16(p)), nil
}

func connectSOCKS(c net.Conn, u *url.URL, addr string, associate bool) (*net.UDPAddr, error) {
	method := byte(0)
	if u.User != nil {
		method = 2
	}
	if _, err := c.Write([]byte{5, 1, method}); err != nil {
		return nil, err
	}
	b := make([]byte, 260)
	if _, err := io.ReadFull(c, b[:2]); err != nil || b[0] != 5 || b[1] != method {
		return nil, denied
	}
	if method == 2 {
		user := u.User.Username()
		pw, _ := u.User.Password()
		if len(user) > 255 || len(pw) > 255 {
			return nil, denied
		}
		req := append([]byte{1, byte(len(user))}, user...)
		if _, err := c.Write(append(append(req, byte(len(pw))), pw...)); err != nil {
			return nil, err
		}
		if _, err := io.ReadFull(c, b[:2]); err != nil || b[0] != 1 || b[1] != 0 {
			return nil, denied
		}
	}
	cmd := byte(1)
	if associate {
		cmd = 3
		addr = "0.0.0.0:0"
	}
	dest, err := address(addr)
	if err != nil {
		return nil, err
	}
	if _, err = c.Write(append([]byte{5, cmd, 0}, dest...)); err != nil {
		return nil, err
	}
	if _, err = io.ReadFull(c, b[:4]); err != nil || b[0] != 5 || b[1] != 0 || b[2] != 0 {
		return nil, denied
	}
	n := 4
	switch b[3] {
	case 1:
	case 4:
		n = 16
	case 3:
		if associate {
			return nil, denied
		}
		if _, err = io.ReadFull(c, b[:1]); err != nil {
			return nil, err
		}
		n = int(b[0])
	default:
		return nil, denied
	}
	if _, err = io.ReadFull(c, b[:n+2]); err != nil {
		return nil, err
	}
	return &net.UDPAddr{IP: net.IP(b[:n]), Port: int(binary.BigEndian.Uint16(b[n:]))}, nil
}
