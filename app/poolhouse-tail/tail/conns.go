package tail

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strings"
)

var (
	tailnetV4 = netip.MustParsePrefix("100.64.0.0/10")
	tailnetV6 = netip.MustParsePrefix("fd7a:115c:a1e0::/48")
)

// Listen takes connections from the tailnet on port.
func (n *Node) Listen(port int) (net.Listener, error) {
	if port < 1 || port > 65535 {
		return nil, fmt.Errorf("%d is not a port", port)
	}
	return n.server.Listen("tcp", fmt.Sprintf(":%d", port))
}

// Dial connects to a tailnet address or `.ts.net` name; nothing is sent outside the tailnet.
func (n *Node) Dial(ctx context.Context, address string) (net.Conn, error) {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		return nil, fmt.Errorf("an address is a host and a port, not %q", address)
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		if ip.Zone() != "" || !onTailnet(ip) {
			return nil, fmt.Errorf("%s is not a tailnet address", host)
		}
	} else if !strings.HasSuffix(strings.ToLower(strings.TrimSuffix(host, ".")), ".ts.net") {
		return nil, errors.New("only a tailnet address or a .ts.net name is dialed")
	}
	conn, err := n.server.Dial(ctx, "tcp", address)
	if err != nil {
		return nil, err
	}
	// A name is looked up by Tailscale; whatever it resolved to must still be on the tailnet.
	if at, err := netip.ParseAddrPort(conn.RemoteAddr().String()); err != nil || !onTailnet(at.Addr()) {
		_ = conn.Close()
		return nil, errors.New("the name did not lead to the tailnet")
	}
	return conn, nil
}

func onTailnet(ip netip.Addr) bool {
	ip = ip.Unmap()
	return tailnetV4.Contains(ip) || tailnetV6.Contains(ip)
}

// Caller is who Tailscale says is at the far end of a connection.
type Caller struct {
	Address string   `json:"address"`
	Node    string   `json:"node"`
	Name    string   `json:"name"`
	User    int64    `json:"user"`
	Tags    []string `json:"tags,omitempty"`
}

// Caller names the far end of conn. Anything Tailscale cannot answer is an error, never a guess.
func (n *Node) Caller(ctx context.Context, conn net.Conn) (*Caller, error) {
	client, err := n.server.LocalClient()
	if err != nil {
		return nil, err
	}
	remote := conn.RemoteAddr().String()
	who, err := client.WhoIs(ctx, remote)
	if err != nil {
		return nil, err
	}
	if who.Node == nil {
		return nil, errors.New("Tailscale does not know the caller")
	}
	return &Caller{Address: remote, Node: string(who.Node.StableID), Name: who.Node.ComputedName, User: int64(who.Node.User),
		Tags: who.Node.Tags}, nil
}
