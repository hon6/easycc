package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"gvisor.dev/gvisor/pkg/tcpip"
	"gvisor.dev/gvisor/pkg/tcpip/stack"
)

func listen(t *testing.T) net.Listener {
	t.Helper()
	l, e := net.Listen("tcp4", "127.0.0.1:0")
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { l.Close() })
	return l
}

func TestPolicy(t *testing.T) {
	for _, cfg := range []config{{}, {Proxy: "direct://x:1"}, {Proxy: "http://x:1", UDP: true}, {Proxy: "socks5://x:1", Relay: "broken"}, {Proxy: "socks5://x:1", Relay: "http://y:2", UDP: true}} {
		if _, err := newRoute(cfg); err == nil {
			t.Fatalf("unsafe route %+v", cfg)
		}
	}
	r, _ := newRoute(config{IP: "192.168.127.2", Proxy: "http://localhost:9999"})
	defer r.close()
	g := gateway{route: r}
	id := stack.TransportEndpointID{RemoteAddress: tcpip.AddrFrom4([4]byte{192, 168, 127, 2}), LocalAddress: tcpip.AddrFrom4([4]byte{8, 8, 8, 8}), LocalPort: 443}
	if g.lookup(id, false) == nil || g.lookup(id, true) != nil {
		t.Fatal("TCP/UDP")
	}
	id.LocalPort = 53
	if g.lookup(id, true) != nil {
		t.Fatal("other DNS")
	}
	id.LocalAddress = tcpip.AddrFrom4([4]byte{192, 168, 127, 1})
	if g.lookup(id, true) == nil {
		t.Fatal("gateway DNS")
	}
	id.LocalPort = 80
	if g.lookup(id, false) != nil {
		t.Fatal("host access")
	}
}

func TestNoFallback(t *testing.T) {
	target := listen(t)
	proxy := listen(t)
	proxy.Close()
	for _, scheme := range []string{"socks5", "http"} {
		r, _ := newRoute(config{Proxy: scheme + "://" + proxy.Addr().String()})
		if _, err := r.dial(context.Background(), target.Addr().String(), false); err == nil {
			t.Fatal("unexpected connection")
		}
		r.close()
	}
	target.(*net.TCPListener).SetDeadline(time.Now().Add(100 * time.Millisecond))
	if _, err := target.Accept(); err == nil {
		t.Fatal("direct connection")
	}
}

func TestChain(t *testing.T) {
	l := listen(t)
	r, _ := newRoute(config{Relay: "http://" + l.Addr().String(), Proxy: "socks5://u:p@exit.invalid:1080"})
	defer r.close()
	go func() {
		c, e := l.Accept()
		if e != nil {
			return
		}
		defer c.Close()
		req, e := http.ReadRequest(bufio.NewReader(c))
		if e != nil || req.Host != "exit.invalid:1080" {
			t.Error("relay")
			return
		}
		io.WriteString(c, "HTTP/1.1 200 OK\r\n\r\n")
		for _, pair := range [][2][]byte{
			{{5, 1, 2}, {5, 2}}, {{1, 1, 'u', 1, 'p'}, {1, 0}}, {{5, 1, 0, 1, 8, 8, 8, 8, 1, 187}, {5, 0, 0, 1, 0, 0, 0, 0, 0, 0, '!'}},
		} {
			b := make([]byte, len(pair[0]))
			io.ReadFull(c, b)
			if !bytes.Equal(b, pair[0]) {
				t.Error("SOCKS request", b)
				return
			}
			c.Write(pair[1])
		}
	}()
	c, e := r.dial(r.ctx, "8.8.8.8:443", false)
	if e != nil {
		t.Fatal(e)
	}
	defer c.Close()
	b, e := io.ReadAll(c)
	if e != nil || string(b) != "!" {
		t.Fatal(e)
	}
}

func TestDNSOverProxy(t *testing.T) {
	q := []byte{0, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 'a', 0, 0, 1, 0, 1}
	answer := bytes.Clone(q)
	answer[2] = 129
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		b, _ := io.ReadAll(req.Body)
		if !bytes.Equal(q, b) || req.URL.Path != "/dns-query" {
			t.Error("query changed")
		}
		w.Write(answer)
	}))
	defer server.Close()
	l := listen(t)
	go func() {
		c, e := l.Accept()
		if e != nil {
			return
		}
		defer c.Close()
		req, e := http.ReadRequest(bufio.NewReader(c))
		if e != nil || req.Host != "1.1.1.1:443" {
			t.Error("DNS not tunneled")
			return
		}
		up, e := net.Dial("tcp", server.Listener.Addr().String())
		if e != nil {
			return
		}
		defer up.Close()
		io.WriteString(c, "HTTP/1.1 200 OK\r\n\r\n")
		go io.Copy(up, c)
		io.Copy(c, up)
	}()
	r, _ := newRoute(config{Proxy: "http://" + l.Addr().String()})
	defer r.close()
	pool := x509.NewCertPool()
	pool.AddCert(server.Certificate())
	r.dns.TLSClientConfig = &tls.Config{RootCAs: pool, ServerName: "127.0.0.1"}
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	go r.resolve(a, true)
	b.SetDeadline(time.Now().Add(3 * time.Second))
	b.Write(q)
	out := make([]byte, len(answer))
	_, e := io.ReadFull(b, out)
	if e != nil || !bytes.Equal(out, answer) {
		t.Fatal("DNS response", e)
	}
}
