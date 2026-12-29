// Package tail is Poolhouse's Tailscale node: a userspace node (tsnet) inside the pool node's own process. It carries bytes and
// says who is calling; pool membership, decided by the pool node, decides access.
package tail

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"tailscale.com/envknob"
	"tailscale.com/logtail"
	"tailscale.com/tsnet"
)

// Node is one running Tailscale node.
type Node struct{ server *tsnet.Server }

// Start starts the node that keeps its state in dir and asks to be called `poolhouse-<device>`. control is empty for Tailscale's
// own control server. authKey signs a node that has no account yet in without a person (the pool hands one over inside the join);
// a node that already holds an account ignores it. A node with neither starts too; its status carries the sign-in link.
func Start(dir, device, control, authKey string) (*Node, error) {
	if !filepath.IsAbs(dir) {
		return nil, errors.New("the node keeps its state in a folder of its own, named by an absolute path")
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	isolate()
	// The sign-in link adds this node to the account of whoever opens it, so tsnet's messages are dropped, not logged.
	silent := func(string, ...any) {}
	server := &tsnet.Server{Dir: dir, Hostname: hostName(device), ControlURL: control, AuthKey: authKey, Logf: silent, UserLogf: silent}
	if err := server.Start(); err != nil {
		return nil, fmt.Errorf("the Tailscale node did not start: %w", err)
	}
	return &Node{server: server}, nil
}

// isolate keeps the node apart from anything the environment says about another Tailscale setup (an auth key or a control
// address would join it somewhere else), asks no router for a port mapping and uploads no logs.
func isolate() {
	for _, entry := range os.Environ() {
		name, value, _ := strings.Cut(entry, "=")
		upper := strings.ToUpper(name)
		if value != "" && (strings.HasPrefix(upper, "TS_") || strings.HasPrefix(upper, "TSNET_")) {
			envknob.Setenv(name, "")
		}
	}
	envknob.Setenv("TS_DISABLE_PORTMAPPER", "true")
	envknob.SetNoLogsNoSupport()
	logtail.Disable()
}

// Close stops the node, which ends its listeners and connections.
func (n *Node) Close() error { return n.server.Close() }

// Status is what the node says about itself.
type Status struct {
	State      string   `json:"state"`
	SignInURL  string   `json:"sign_in_url,omitempty"`
	DNSName    string   `json:"dns_name,omitempty"`
	Addresses  []string `json:"addresses,omitempty"`
	KeyExpires string   `json:"key_expires,omitempty"`
	Expired    bool     `json:"expired,omitempty"`
}

// Status reads the node's state now.
func (n *Node) Status(ctx context.Context) (*Status, error) {
	client, err := n.server.LocalClient()
	if err != nil {
		return nil, err
	}
	seen, err := client.StatusWithoutPeers(ctx)
	if err != nil {
		return nil, err
	}
	out := &Status{State: seen.BackendState, SignInURL: seen.AuthURL}
	if me := seen.Self; me != nil {
		out.DNSName = strings.TrimSuffix(me.DNSName, ".")
		out.Expired = me.Expired
		if me.KeyExpiry != nil {
			out.KeyExpires = me.KeyExpiry.UTC().Format(time.RFC3339)
		}
	}
	for _, address := range seen.TailscaleIPs {
		out.Addresses = append(out.Addresses, address.String())
	}
	return out, nil
}

// SignIn asks for a sign-in link, the first one or a renewal, and waits for it until ctx ends.
func (n *Node) SignIn(ctx context.Context) (*Status, error) {
	client, err := n.server.LocalClient()
	if err != nil {
		return nil, err
	}
	now, err := n.Status(ctx)
	if err != nil {
		return nil, err
	}
	// A link already given stays good: asking again would replace it under the person reading it.
	if now.SignInURL == "" {
		if err := client.StartLoginInteractive(ctx); err != nil {
			return nil, err
		}
	}
	tick := time.NewTicker(250 * time.Millisecond)
	defer tick.Stop()
	for now.SignInURL == "" {
		select {
		case <-ctx.Done():
			return nil, errors.New("Tailscale gave no sign-in link: check the network and try again")
		case <-tick.C:
		}
		if now, err = n.Status(ctx); err != nil {
			return nil, err
		}
	}
	return now, nil
}

// SignOut forgets the account the node is signed in to.
func (n *Node) SignOut(ctx context.Context) error {
	client, err := n.server.LocalClient()
	if err != nil {
		return err
	}
	return client.Logout(ctx)
}

// hostName is the machine name the node asks for: `poolhouse-` and what of the device's name a DNS label can hold.
func hostName(device string) string {
	var kept strings.Builder
	dash := false
	for _, r := range strings.ToLower(device) {
		switch {
		case r >= 'a' && r <= 'z' || r >= '0' && r <= '9':
			if dash && kept.Len() > 0 {
				kept.WriteByte('-')
			}
			dash = false
			kept.WriteRune(r)
		default:
			dash = true
		}
	}
	name := "poolhouse"
	if kept.Len() > 0 {
		name += "-" + kept.String()
	}
	if len(name) > 63 {
		name = strings.TrimRight(name[:63], "-")
	}
	return name
}
