package main

import (
	"bytes"
	"net"
	"time"
)

// Only single-hop SOCKS5 with a relay on the authenticated TCP peer.
// A relay cannot redirect packets to some other host. No UDP fallback.
type association struct {
	net.Conn
	control net.Conn
	header  []byte
}

func udpTunnel(control net.Conn, relay *net.UDPAddr, target string) (net.Conn, error) {
	peer := control.RemoteAddr().(*net.TCPAddr).IP
	if relay.Port == 0 || (!relay.IP.IsUnspecified() && !relay.IP.Equal(peer)) {
		return control, denied
	}
	relay.IP = peer
	a, err := address(target)
	if err != nil {
		return control, err
	}
	data, err := net.DialUDP("udp", nil, relay)
	if err != nil {
		return control, err
	}
	c := &association{data, control, append([]byte{0, 0, 0}, a...)}
	control.SetDeadline(time.Time{})
	go func() { var b [1]byte; control.Read(b[:]); c.Close() }()
	return c, nil
}
func (c *association) Close() error { c.control.Close(); return c.Conn.Close() }
func (c *association) Read(p []byte) (int, error) {
	c.SetReadDeadline(time.Now().Add(90 * time.Second))
	n, err := c.Conn.Read(p)
	if err != nil {
		return 0, err
	}
	if !bytes.HasPrefix(p[:n], c.header) {
		return 0, denied
	}
	return copy(p, p[len(c.header):n]), nil
}
func (c *association) Write(p []byte) (int, error) {
	n, err := c.Conn.Write(append(c.header, p...))
	return max(0, n-len(c.header)), err
}
