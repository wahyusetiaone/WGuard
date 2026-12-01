// wgtcp — WireGuard peer in pure userspace, transport over TCP.
//
// This VM cannot use UDP at all (sendto/recvfrom return EPERM) and cannot
// create TUN devices outside a user namespace, so a normal WireGuard client
// cannot run here. Instead this program:
//   - runs wireguard-go with a custom conn.Bind that carries WG packets
//     over a TCP connection (4-byte big-endian length framing) to a relay
//     on Cloud D, which converts them back to UDP for the real wg0 server;
//   - uses gVisor netstack as the TUN device, so no kernel interface is
//     needed at all;
//   - forwards local TCP ports through the tunnel (ADB to the phone, plus
//     the WG panel for testing);
//   - serves a SOCKS5 proxy on 127.0.0.1:18000 as a generic gateway into
//     the tunnel, so ANY tunnel IP:port (e.g. SSH to 10.200.200.1:22)
//     works without adding a forward per port.
//
// The private key is read from the wg config file and never logged.
//
// v1.2.0: forwards are configurable via repeatable flags, added on top of
// the built-in defaults (no rebuild needed to add a port):
//   -forward local=tunnel   outbound, e.g. -forward 127.0.0.1:18089=10.200.200.31:8080
//   -reverse tunnel=local   inbound,  e.g. -reverse 10.200.200.4:8080=127.0.0.1:8080
// Built-in defaults: forward 127.0.0.1:15555 -> 10.200.200.3:5555 (ADB),
// 127.0.0.1:18088 -> 10.200.200.1:8088 (panel); reverse <own-tunnel-IP>:22
// -> 127.0.0.1:22 (SSH into this VM); SOCKS5 on 127.0.0.1:18000.
package main

import (
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/netstack"
)

const maxFrame = 65535

// ---------------------------------------------------------------------------
// Config file parsing (standard wg .conf format, base64 keys).
// ---------------------------------------------------------------------------

type wgConfig struct {
	privateKeyB64 string
	address       netip.Addr
	mtu           int
	peerKeyB64    string
	allowedIPs    []string
	keepalive     int
}

func parseConfig(path string) (*wgConfig, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	cfg := &wgConfig{mtu: 1420}
	section := ""
	for _, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") || strings.HasPrefix(line, ";") {
			continue
		}
		if strings.HasPrefix(line, "[") {
			section = strings.Trim(line, "[]")
			continue
		}
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		k, v = strings.TrimSpace(k), strings.TrimSpace(v)
		switch section {
		case "Interface":
			switch k {
			case "PrivateKey":
				cfg.privateKeyB64 = v
			case "Address":
				addr, err := netip.ParsePrefix(v)
				if err != nil {
					return nil, fmt.Errorf("bad Address %q: %w", v, err)
				}
				cfg.address = addr.Addr()
			case "MTU":
				fmt.Sscanf(v, "%d", &cfg.mtu)
			}
		case "Peer":
			switch k {
			case "PublicKey":
				cfg.peerKeyB64 = v
			case "AllowedIPs":
				for _, ip := range strings.Split(v, ",") {
					cfg.allowedIPs = append(cfg.allowedIPs, strings.TrimSpace(ip))
				}
			case "PersistentKeepalive":
				fmt.Sscanf(v, "%d", &cfg.keepalive)
			}
		}
	}
	if cfg.privateKeyB64 == "" || cfg.peerKeyB64 == "" || !cfg.address.IsValid() {
		return nil, fmt.Errorf("config %s is missing PrivateKey, PublicKey or Address", path)
	}
	return cfg, nil
}

func b64ToHex(s string) (string, error) {
	raw, err := base64.StdEncoding.DecodeString(s)
	if err != nil {
		return "", err
	}
	if len(raw) != 32 {
		return "", fmt.Errorf("key is %d bytes, want 32", len(raw))
	}
	return hex.EncodeToString(raw), nil
}

// ---------------------------------------------------------------------------
// TCP transport for WireGuard packets.
// ---------------------------------------------------------------------------

type tcpEndpoint struct{}

func (tcpEndpoint) ClearSrc()           {}
func (tcpEndpoint) SrcToString() string { return "tcp:local" }
func (tcpEndpoint) DstToString() string { return "tcp:relay" }
func (tcpEndpoint) DstToBytes() []byte  { return []byte{127, 0, 0, 1} }
func (tcpEndpoint) DstIP() netip.Addr   { return netip.AddrFrom4([4]byte{127, 0, 0, 1}) }
func (tcpEndpoint) SrcIP() netip.Addr   { return netip.AddrFrom4([4]byte{127, 0, 0, 1}) }

type tcpBind struct {
	mu      sync.Mutex
	conn    net.Conn
	addr    string
	packets chan []byte
	stop    chan struct{}
	wg      sync.WaitGroup
}

func newTCPBind(addr string) *tcpBind {
	return &tcpBind{
		addr:    addr,
		packets: make(chan []byte, 128),
		stop:    make(chan struct{}),
	}
}

func (b *tcpBind) dial() (net.Conn, error) {
	var d net.Dialer
	d.Timeout = 5 * time.Second
	return d.Dial("tcp", b.addr)
}

func (b *tcpBind) reader(stop chan struct{}) {
	defer b.wg.Done()
	backoff := time.Second
	for {
		select {
		case <-stop:
			return
		default:
		}
		c, err := b.dial()
		if err != nil {
			log.Printf("tcpBind: dial %s failed: %v (retry in %v)", b.addr, err, backoff)
			select {
			case <-stop:
				return
			case <-time.After(backoff):
			}
			if backoff < 30*time.Second {
				backoff *= 2
			}
			continue
		}
		backoff = time.Second
		b.mu.Lock()
		b.conn = c
		b.mu.Unlock()
		log.Printf("tcpBind: connected to %s", b.addr)
		for {
			hdr := make([]byte, 4)
			if _, err := io.ReadFull(c, hdr); err != nil {
				break
			}
			ln := binary.BigEndian.Uint32(hdr)
			if ln == 0 || ln > maxFrame {
				log.Printf("tcpBind: bad frame length %d", ln)
				break
			}
			buf := make([]byte, ln)
			if _, err := io.ReadFull(c, buf); err != nil {
				break
			}
			select {
			case b.packets <- buf:
			case <-stop:
				c.Close()
				return
			}
		}
		b.mu.Lock()
		if b.conn == c {
			b.conn = nil
		}
		b.mu.Unlock()
		c.Close()
		log.Printf("tcpBind: connection lost, reconnecting")
	}
}

func (b *tcpBind) Open(port uint16) ([]conn.ReceiveFunc, uint16, error) {
	// The device may Close() the bind before it is ever Open()ed (during
	// IpcSet) and may Open() it again after a Close() (BindUpdate). Each
	// generation therefore gets a fresh stop channel; closing the old one
	// must not poison the next generation.
	b.mu.Lock()
	if b.stop == nil {
		b.stop = make(chan struct{})
	}
	stop := b.stop
	b.mu.Unlock()
	b.wg.Add(1)
	go b.reader(stop)
	fn := func(packets [][]byte, sizes []int, eps []conn.Endpoint) (int, error) {
		select {
		case pkt := <-b.packets:
			copy(packets[0], pkt)
			sizes[0] = len(pkt)
			eps[0] = tcpEndpoint{}
			return 1, nil
		case <-stop:
			return 0, net.ErrClosed
		}
	}
	return []conn.ReceiveFunc{fn}, 0, nil
}

func (b *tcpBind) Close() error {
	b.mu.Lock()
	if b.stop != nil {
		close(b.stop)
		b.stop = nil
	}
	if b.conn != nil {
		b.conn.Close()
		b.conn = nil
	}
	b.mu.Unlock()
	return nil
}

func (b *tcpBind) SetMark(mark uint32) error { return nil }

func (b *tcpBind) Send(bufs [][]byte, ep conn.Endpoint) error {
	b.mu.Lock()
	c := b.conn
	b.mu.Unlock()
	if c == nil {
		return fmt.Errorf("tcpBind: not connected")
	}
	for _, buf := range bufs {
		frame := make([]byte, 4+len(buf))
		binary.BigEndian.PutUint32(frame, uint32(len(buf)))
		copy(frame[4:], buf)
		c.SetWriteDeadline(time.Now().Add(5 * time.Second))
		if _, err := c.Write(frame); err != nil {
			b.mu.Lock()
			if b.conn == c {
				b.conn = nil
			}
			b.mu.Unlock()
			c.Close()
			return err
		}
	}
	return nil
}

func (b *tcpBind) ParseEndpoint(s string) (conn.Endpoint, error) {
	return tcpEndpoint{}, nil
}

func (b *tcpBind) BatchSize() int { return 1 }

// ---------------------------------------------------------------------------
// TCP forwarding through the tunnel.
// ---------------------------------------------------------------------------

func forwardTCP(listenAddr string, tnet *netstack.Net, target netip.AddrPort) {
	ln, err := net.Listen("tcp", listenAddr)
	if err != nil {
		log.Fatalf("listen %s: %v", listenAddr, err)
	}
	log.Printf("forward %s -> %s", listenAddr, target)
	for {
		client, err := ln.Accept()
		if err != nil {
			log.Printf("accept %s: %v", listenAddr, err)
			continue
		}
		go func(client net.Conn) {
			defer client.Close()
			remote, err := tnet.DialTCPAddrPort(target)
			if err != nil {
				log.Printf("dial %s via tunnel: %v", target, err)
				return
			}
			defer remote.Close()
			done := make(chan struct{}, 2)
			go func() {
				io.Copy(remote, client)
				done <- struct{}{}
			}()
			go func() {
				io.Copy(client, remote)
				done <- struct{}{}
			}()
			<-done
		}(client)
	}
}

// ---------------------------------------------------------------------------
// Reverse forward INTO the tunnel (Muse D pattern).
// forwardTCP listens on localhost and dials out through the tunnel; this is
// the opposite direction: listen INSIDE the netstack on our own tunnel
// address, and proxy each accepted connection out to a localhost service
// on the host. That is how a tunnel peer can reach a service on this VM
// (e.g. SSH to 10.200.200.4:22) without a kernel TUN device: the inbound
// TCP connection is accepted in userspace by the netstack and forwarded
// to 127.0.0.1, byte-copied both ways.
// ---------------------------------------------------------------------------

func forwardReverse(listenAddr netip.AddrPort, tnet *netstack.Net, target string) {
	ln, err := tnet.ListenTCPAddrPort(listenAddr)
	if err != nil {
		log.Fatalf("reverse listen %s: %v", listenAddr, err)
	}
	log.Printf("reverse forward %s -> %s", listenAddr, target)
	for {
		client, err := ln.Accept()
		if err != nil {
			log.Printf("reverse accept %s: %v", listenAddr, err)
			continue
		}
		go func(client net.Conn) {
			defer client.Close()
			remote, err := net.Dial("tcp", target)
			if err != nil {
				log.Printf("reverse dial %s: %v", target, err)
				return
			}
			defer remote.Close()
			done := make(chan struct{}, 2)
			go func() {
				io.Copy(remote, client)
				done <- struct{}{}
			}()
			go func() {
				io.Copy(client, remote)
				done <- struct{}{}
			}()
			<-done
		}(client)
	}
}

// ---------------------------------------------------------------------------
// SOCKS5 proxy through the tunnel (generic gateway, no per-port forwards).
// One listener on 127.0.0.1:18000: any TCP target inside the tunnel
// (10.200.200.0/24) can be reached via SOCKS5, e.g. SSH:
//   ssh -o ProxyCommand="nc -X 5 -x 127.0.0.1:18000 %h %p" root@10.200.200.1
// Only IP literals are supported (no domain names: there is no DNS client
// in the netstack, and public names would not route through the tunnel
// anyway). No authentication (localhost only, same as the other forwards).
// ---------------------------------------------------------------------------

func serveSOCKS5(listenAddr string, tnet *netstack.Net) {
	ln, err := net.Listen("tcp", listenAddr)
	if err != nil {
		log.Fatalf("socks5 listen %s: %v", listenAddr, err)
	}
	log.Printf("socks5 proxy on %s (tunnel gateway)", listenAddr)
	for {
		client, err := ln.Accept()
		if err != nil {
			log.Printf("socks5 accept %s: %v", listenAddr, err)
			continue
		}
		go handleSOCKS5(client, tnet)
	}
}

func socks5Fail(c net.Conn, rep byte) {
	// VER REP RSV ATYP(IPv4) BND.ADDR(0.0.0.0) BND.PORT(0)
	c.Write([]byte{0x05, rep, 0x00, 0x01, 0, 0, 0, 0, 0, 0})
}

func handleSOCKS5(client net.Conn, tnet *netstack.Net) {
	defer client.Close()
	// Greeting: VER NMETHODS METHODS
	hdr := make([]byte, 2)
	if _, err := io.ReadFull(client, hdr); err != nil || hdr[0] != 0x05 {
		return
	}
	methods := make([]byte, int(hdr[1]))
	if _, err := io.ReadFull(client, methods); err != nil {
		return
	}
	// No authentication.
	if _, err := client.Write([]byte{0x05, 0x00}); err != nil {
		return
	}
	// Request: VER CMD RSV ATYP DST.ADDR DST.PORT
	req := make([]byte, 4)
	if _, err := io.ReadFull(client, req); err != nil || req[0] != 0x05 {
		return
	}
	if req[1] != 0x01 { // only CONNECT
		socks5Fail(client, 0x07)
		return
	}
	var ip netip.Addr
	switch req[3] {
	case 0x01: // IPv4
		b := make([]byte, 4)
		if _, err := io.ReadFull(client, b); err != nil {
			return
		}
		ip, _ = netip.AddrFromSlice(b)
	case 0x04: // IPv6
		b := make([]byte, 16)
		if _, err := io.ReadFull(client, b); err != nil {
			return
		}
		ip, _ = netip.AddrFromSlice(b)
	case 0x03: // domain: not supported (no DNS through the tunnel)
		socks5Fail(client, 0x08)
		return
	default:
		socks5Fail(client, 0x08)
		return
	}
	if !ip.IsValid() {
		socks5Fail(client, 0x08)
		return
	}
	portBytes := make([]byte, 2)
	if _, err := io.ReadFull(client, portBytes); err != nil {
		return
	}
	port := int(binary.BigEndian.Uint16(portBytes))
	target := netip.AddrPortFrom(ip, uint16(port))
	remote, err := tnet.DialTCPAddrPort(target)
	if err != nil {
		log.Printf("socks5 dial %s: %v", target, err)
		socks5Fail(client, 0x05)
		return
	}
	defer remote.Close()
	// Success reply (BND.ADDR 0.0.0.0:0).
	if _, err := client.Write([]byte{0x05, 0x00, 0x00, 0x01, 0, 0, 0, 0, 0, 0}); err != nil {
		return
	}
	done := make(chan struct{}, 2)
	go func() {
		io.Copy(remote, client)
		done <- struct{}{}
	}()
	go func() {
		io.Copy(client, remote)
		done <- struct{}{}
	}()
	<-done
}

// ---------------------------------------------------------------------------
// Repeatable -forward / -reverse flags (v1.2.0).
// Both are ADDITIONAL on top of the built-in defaults, never a replacement.
// A malformed spec fails fast at startup with a clear message; it is never
// silently skipped.
// ---------------------------------------------------------------------------

type multiFlag []string

func (m *multiFlag) String() string { return strings.Join(*m, ",") }
func (m *multiFlag) Set(v string) error {
	*m = append(*m, v)
	return nil
}

// -forward local=tunnel, e.g. 127.0.0.1:18089=10.200.200.31:8080
func parseForwardSpec(spec string) (listen string, target netip.AddrPort, err error) {
	listen, targetStr, ok := strings.Cut(spec, "=")
	if !ok || listen == "" || targetStr == "" {
		return "", netip.AddrPort{}, fmt.Errorf("bad -forward %q: want listen=target, e.g. 127.0.0.1:18089=10.200.200.31:8080", spec)
	}
	if _, err := net.ResolveTCPAddr("tcp", listen); err != nil {
		return "", netip.AddrPort{}, fmt.Errorf("bad -forward %q: bad listen address: %v", spec, err)
	}
	target, err = netip.ParseAddrPort(targetStr)
	if err != nil {
		return "", netip.AddrPort{}, fmt.Errorf("bad -forward %q: bad target: %v", spec, err)
	}
	return listen, target, nil
}

// -reverse tunnel=local, e.g. 10.200.200.4:8080=127.0.0.1:8080
func parseReverseSpec(spec string) (listen netip.AddrPort, target string, err error) {
	listenStr, target, ok := strings.Cut(spec, "=")
	if !ok || listenStr == "" || target == "" {
		return netip.AddrPort{}, "", fmt.Errorf("bad -reverse %q: want listen=target, e.g. 10.200.200.4:8080=127.0.0.1:8080", spec)
	}
	listen, err = netip.ParseAddrPort(listenStr)
	if err != nil {
		return netip.AddrPort{}, "", fmt.Errorf("bad -reverse %q: bad listen address: %v", spec, err)
	}
	if _, err := net.ResolveTCPAddr("tcp", target); err != nil {
		return netip.AddrPort{}, "", fmt.Errorf("bad -reverse %q: bad target: %v", spec, err)
	}
	return listen, target, nil
}

// ---------------------------------------------------------------------------
// Main.
// ---------------------------------------------------------------------------

func main() {
	configPath := flag.String("config", "", "WireGuard .conf file (default ~/workspace/wg-muse-a.conf)")
	relayAddr := flag.String("relay", "217.216.146.111:48213", "TCP address of the WG packet relay (direct public port; use 127.0.0.1:51822 for the old SSH-tunnelled mode)")
	var extraForwards multiFlag
	var extraReverses multiFlag
	flag.Var(&extraForwards, "forward", "Extra outbound forward local=tunnel, e.g. -forward 127.0.0.1:18089=10.200.200.31:8080 (repeatable, added on top of the built-in 15555/18088 forwards)")
	flag.Var(&extraReverses, "reverse", "Extra inbound reverse forward tunnel=local, e.g. -reverse 10.200.200.4:8080=127.0.0.1:8080 (repeatable, added on top of the built-in reverse <own-tunnel-IP>:22 -> 127.0.0.1:22)")
	flag.Parse()
	if *configPath == "" {
		home, _ := os.UserHomeDir()
		*configPath = home + "/workspace/wg-muse-a.conf"
	}

	cfg, err := parseConfig(*configPath)
	if err != nil {
		log.Fatalf("config: %v", err)
	}
	privHex, err := b64ToHex(cfg.privateKeyB64)
	if err != nil {
		log.Fatalf("private key: %v", err)
	}
	peerHex, err := b64ToHex(cfg.peerKeyB64)
	if err != nil {
		log.Fatalf("peer key: %v", err)
	}

	tunDev, tnet, err := netstack.CreateNetTUN(
		[]netip.Addr{cfg.address}, nil, cfg.mtu)
	if err != nil {
		log.Fatalf("CreateNetTUN: %v", err)
	}
	log.Printf("tunnel interface up as %s (mtu %d)", cfg.address, cfg.mtu)

	bind := newTCPBind(*relayAddr)
	logger := device.NewLogger(device.LogLevelVerbose, "wg: ")
	dev := device.NewDevice(tunDev, bind, logger)

	var uapi strings.Builder
	fmt.Fprintf(&uapi, "private_key=%s\n", privHex)
	fmt.Fprintf(&uapi, "public_key=%s\n", peerHex)
	fmt.Fprintf(&uapi, "endpoint=%s\n", *relayAddr)
	for _, ip := range cfg.allowedIPs {
		fmt.Fprintf(&uapi, "allowed_ip=%s\n", ip)
	}
	if cfg.keepalive > 0 {
		fmt.Fprintf(&uapi, "persistent_keepalive_interval=%d\n", cfg.keepalive)
	}
	if err := dev.IpcSet(uapi.String()); err != nil {
		log.Fatalf("IpcSet: %v", err)
	}
	if err := dev.Up(); err != nil {
		log.Fatalf("device up: %v", err)
	}
	log.Printf("wireguard device up, peer via tcp relay %s", *relayAddr)

	// Local forwards through the tunnel.
	go forwardTCP("127.0.0.1:15555", tnet, netip.MustParseAddrPort("10.200.200.3:5555")) // ADB (phone)
	go forwardTCP("127.0.0.1:18088", tnet, netip.MustParseAddrPort("10.200.200.1:8088")) // WG panel

	// Extra outbound forwards from -forward flags (fail fast on bad spec).
	for _, spec := range extraForwards {
		listen, target, err := parseForwardSpec(spec)
		if err != nil {
			log.Fatalf("flag: %v", err)
		}
		go forwardTCP(listen, tnet, target)
	}

	// Reverse forward INTO the tunnel (Muse D pattern): listen inside the
	// netstack on our own tunnel address and proxy to the host sshd, so a
	// tunnel peer can SSH to <own-tunnel-IP>:22 without a kernel TUN device.
	// The listen address uses this peer's own tunnel IP from its .conf, so
	// the same binary works on any Muse VM (each peer gets its own IP).
	go forwardReverse(netip.AddrPortFrom(cfg.address, 22), tnet, "127.0.0.1:22")

	// Extra inbound reverse forwards from -reverse flags (fail fast on bad spec).
	for _, spec := range extraReverses {
		listen, target, err := parseReverseSpec(spec)
		if err != nil {
			log.Fatalf("flag: %v", err)
		}
		go forwardReverse(listen, tnet, target)
	}

	// Generic SOCKS5 gateway into the tunnel (no per-port forwards needed).
	go serveSOCKS5("127.0.0.1:18000", tnet)

	// Status endpoint (private key stripped).
	http.HandleFunc("/status", func(w http.ResponseWriter, r *http.Request) {
		out, err := dev.IpcGet()
		if err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		var lines []string
		for _, line := range strings.Split(out, "\n") {
			if strings.HasPrefix(line, "private_key=") || strings.HasPrefix(line, "preshared_key=") {
				continue
			}
			lines = append(lines, line)
		}
		w.Header().Set("Content-Type", "text/plain")
		fmt.Fprint(w, strings.Join(lines, "\n"))
	})
	http.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, "ok")
	})
	go func() {
		log.Printf("status on http://127.0.0.1:18080/status")
		if err := http.ListenAndServe("127.0.0.1:18080", nil); err != nil {
			log.Printf("status server: %v", err)
		}
	}()

	// Wait for a termination signal.
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, syscall.SIGINT, syscall.SIGTERM)
	<-sig
	log.Printf("shutting down")
	dev.Close()
	_ = context.Background()
}
