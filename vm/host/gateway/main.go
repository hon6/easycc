// Host-only Ethernet backend for the isolated guest NIC.
// One process per environment. Only length-prefixed Ethernet frames cross the VM boundary.
package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	"gvisor.dev/gvisor/pkg/buffer"
	"gvisor.dev/gvisor/pkg/tcpip"
	"gvisor.dev/gvisor/pkg/tcpip/adapters/gonet"
	"gvisor.dev/gvisor/pkg/tcpip/header"
	"gvisor.dev/gvisor/pkg/tcpip/link/channel"
	"gvisor.dev/gvisor/pkg/tcpip/network/ipv4"
	"gvisor.dev/gvisor/pkg/tcpip/stack"
	"gvisor.dev/gvisor/pkg/tcpip/transport/tcp"
	"gvisor.dev/gvisor/pkg/tcpip/transport/udp"
	"gvisor.dev/gvisor/pkg/waiter"
)

const resolver = "192.168.127.1"

var gatewayMAC = []byte{2, 0, 0, 0, 0, 1}

type gateway struct {
	route *route
	slots chan struct{}
}

func (g *gateway) lookup(id stack.TransportEndpointID, datagram bool) *route {
	r := g.route
	if r == nil || id.RemoteAddress.String() != r.IP {
		return nil
	}
	if r.ctx.Err() != nil || id.LocalPort == 0 {
		return nil
	}
	if id.LocalPort == 53 {
		if id.LocalAddress.String() == resolver {
			return r
		}
		return nil
	}
	ip := net.ParseIP(id.LocalAddress.String())
	if !ip.IsGlobalUnicast() || ip.IsPrivate() || datagram && !r.UDP {
		return nil
	}
	return r
}

func (g *gateway) forward(r *route, id stack.TransportEndpointID, c net.Conn, datagram bool, up net.Conn) {
	defer c.Close()

	select {
	case g.slots <- struct{}{}:
		defer func() { <-g.slots }()
	default:
		return
	}
	stop := context.AfterFunc(r.ctx, func() { c.Close() })
	defer stop()
	if id.LocalPort == 53 {
		r.resolve(c, datagram)
		return
	}
	if datagram {
		var err error
		up, err = r.dial(r.ctx, destination(id), true)
		if err != nil {
			return
		}
		defer up.Close()
	}
	end := context.AfterFunc(r.ctx, func() { up.Close() })
	defer end()
	done := make(chan struct{}, 2)
	pump := func(dst, src net.Conn) {
		io.CopyBuffer(dst, src, make([]byte, 65536))
		done <- struct{}{}
	}
	go pump(c, up)
	go pump(up, c)
	<-done
}

// DoH transport has a fixed destination and no host resolver or proxy fallback.
// Return real DNS answers, including negative answers and TTLs.
func (r *route) resolve(c net.Conn, datagram bool) {
	for {
		c.SetDeadline(time.Now().Add(15 * time.Second))
		q := make([]byte, 65535)
		if datagram {
			n, err := c.Read(q)
			if err != nil {
				return
			}
			q = q[:n]
		} else {
			var n uint16
			if binary.Read(c, binary.BigEndian, &n) != nil {
				return
			}
			q = q[:n]
			if _, err := io.ReadFull(c, q); err != nil {
				return
			}
		}
		if len(q) < 12 {
			return
		}
		ctx, cancel := context.WithTimeout(r.ctx, 10*time.Second)
		req, _ := http.NewRequestWithContext(ctx, "POST", "https://1.1.1.1/dns-query", bytes.NewReader(q))
		req.Header.Set("Content-Type", "application/dns-message")
		req.Header.Set("Accept", "application/dns-message")
		res, err := r.dns.RoundTrip(req)
		if err != nil {
			cancel()
			return
		}
		body, err := io.ReadAll(io.LimitReader(res.Body, 65536))
		res.Body.Close()
		cancel()
		if err != nil || res.StatusCode != 200 || len(body) < 12 || len(body) > 65535 || !bytes.Equal(q[:2], body[:2]) {
			return
		}
		if !datagram {
			body = append(binary.BigEndian.AppendUint16(nil, uint16(len(body))), body...)
		}
		if _, err = c.Write(body); err != nil {
			return
		}
	}
}

func destination(id stack.TransportEndpointID) string {
	return net.JoinHostPort(id.LocalAddress.String(), strconv.Itoa(int(id.LocalPort)))
}

func (g *gateway) network() *channel.Endpoint {
	s := stack.New(stack.Options{NetworkProtocols: []stack.NetworkProtocolFactory{ipv4.NewProtocol}, TransportProtocols: []stack.TransportProtocolFactory{tcp.NewProtocol, udp.NewProtocol}})
	link := channel.New(1024, 1500, "")
	for _, e := range []tcpip.Error{s.CreateNIC(1, link), s.SetPromiscuousMode(1, true), s.SetSpoofing(1, true)} {
		if e != nil {
			log.Fatal(e)
		}
	}
	s.SetRouteTable([]tcpip.Route{{Destination: header.IPv4EmptySubnet, NIC: 1}})
	t := tcp.NewForwarder(s, 0, 512, func(req *tcp.ForwarderRequest) {
		id := req.ID()
		r := g.lookup(id, false)
		if r == nil {
			req.Complete(true)
			return
		}
		// Only acknowledge SYN once the upstream has accepted CONNECT.
		var up net.Conn
		if id.LocalPort != 53 {
			var err error
			up, err = r.dial(r.ctx, destination(id), false)
			if err != nil {
				req.Complete(true)
				return
			}
			defer up.Close()
		}
		var w waiter.Queue
		ep, err := req.CreateEndpoint(&w)
		req.Complete(err != nil)
		if err == nil {
			g.forward(r, id, gonet.NewTCPConn(&w, ep), false, up)
		}
	})
	u := udp.NewForwarder(s, func(req *udp.ForwarderRequest) bool {
		id := req.ID()
		r := g.lookup(id, true)
		if r == nil {
			return false
		}
		var w waiter.Queue
		ep, err := req.CreateEndpoint(&w)
		if err != nil {
			return false
		}
		go g.forward(r, id, gonet.NewUDPConn(&w, ep), true, nil)
		return true
	})
	s.SetTransportProtocolHandler(tcp.ProtocolNumber, t.HandlePacket)
	s.SetTransportProtocolHandler(udp.ProtocolNumber, u.HandlePacket)
	return link
}
func (g *gateway) serve(fd net.Conn, mac net.HardwareAddr) error {
	link := g.network()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() {
		for {
			p := link.ReadContext(ctx)
			if p == nil {
				return
			}
			frame := make([]byte, 0, 1514)
			frame = append(frame, mac...)
			frame = append(frame, gatewayMAC...)
			frame = append(frame, 8, 0)
			for _, b := range p.AsSlices() {
				frame = append(frame, b...)
			}
			p.DecRef()
			if _, err := fd.Write(append(binary.BigEndian.AppendUint16(nil, uint16(len(frame))), frame...)); err != nil {
				fd.Close()
				return
			}
		}
	}()
	for {
		var length uint16
		if err := binary.Read(fd, binary.BigEndian, &length); err != nil {
			return err
		}
		n := int(length)
		if n > 1514 {
			return denied
		}
		frame := make([]byte, n)
		if _, err := io.ReadFull(fd, frame); err != nil {
			return err
		}
		if n < 34 || !bytes.Equal(frame[:6], gatewayMAC) || !bytes.Equal(frame[6:12], mac) || frame[12] != 8 || frame[13] != 0 || frame[14]>>4 != 4 {
			continue
		}
		if frame[23] != 6 && frame[23] != 17 {
			continue
		}
		p := stack.NewPacketBuffer(stack.PacketBufferOptions{Payload: buffer.MakeWithData(frame[14:n])})
		link.InjectInbound(ipv4.ProtocolNumber, p)
		p.DecRef()
	}
}
func main() {
	if len(os.Args) != 3 {
		log.Fatal("need socket and guest MAC")
	}
	mac, err := net.ParseMAC(os.Args[2])
	if err != nil || len(mac) != 6 {
		log.Fatal("invalid MAC")
	}
	var c config
	if json.NewDecoder(os.Stdin).Decode(&c) != nil {
		log.Fatal("invalid configuration")
	}
	r, err := newRoute(c)
	if err != nil {
		log.Fatal(denied)
	}
	defer r.close()
	g := &gateway{route: r, slots: make(chan struct{}, 2048)}
	go func() {
		for range time.Tick(time.Second) {
			if os.Getppid() == 1 {
				os.Exit(0)
			}
		}
	}()
	for {
		fd, err := net.Dial("unix", os.Args[1])
		if err == nil {
			g.serve(fd, mac)
			fd.Close()
			return
		}
		time.Sleep(250 * time.Millisecond)
	}
}
