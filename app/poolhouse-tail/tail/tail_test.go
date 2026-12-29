package tail

// Real tsnet nodes against Tailscale's own test control server and relay, all on loopback: no account, nothing leaves the machine.

import (
	"context"
	"io"
	"net"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"tailscale.com/net/netns"
	"tailscale.com/tailcfg"
	"tailscale.com/tstest/integration"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/logger"
)

func control(t *testing.T, signIn bool) (string, *testcontrol.Server) {
	netns.SetEnabled(false)
	t.Cleanup(func() { netns.SetEnabled(true) })
	server := &testcontrol.Server{
		DERPMap:        integration.RunDERPAndSTUN(t, logger.Discard, "127.0.0.1"),
		DNSConfig:      &tailcfg.DNSConfig{Proxied: true},
		MagicDNSDomain: "tail-scale.ts.net",
		Logf:           logger.Discard,
		RequireAuth:    signIn,
	}
	server.HTTPTestServer = httptest.NewServer(server)
	t.Cleanup(server.HTTPTestServer.Close)
	return server.HTTPTestServer.URL, server
}

func start(t *testing.T, url, name string) *Node {
	node, err := Start(t.TempDir(), name, url, "")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = node.Close() })
	return node
}

func running(t *testing.T, ctx context.Context, node *Node) *Status {
	for {
		now, err := node.Status(ctx)
		if err != nil {
			t.Fatal(err)
		}
		if now.State == "Running" && len(now.Addresses) > 0 {
			return now
		}
		select {
		case <-ctx.Done():
			t.Fatalf("the node stayed %s", now.State)
		case <-time.After(100 * time.Millisecond):
		}
	}
}

func TestSignInLinkThenRunning(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	url, server := control(t, true)
	node := start(t, url, "My Phone!")
	asked, err := node.SignIn(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(asked.SignInURL, url+"/auth/") {
		t.Fatalf("the link is not the control server's (state %s)", asked.State)
	}
	if !server.CompleteAuth(asked.SignInURL) {
		t.Fatal("the control server did not take the link")
	}
	running(t, ctx, node)
}

func TestAuthKeyJoinsWithoutASignIn(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	url, server := control(t, false)
	server.RequireAuthKey = "tskey-test"
	node, err := Start(t.TempDir(), "phone", url, "tskey-test")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = node.Close() })
	if now := running(t, ctx, node); now.SignInURL != "" {
		t.Fatal("a sign-in link was asked for")
	}
}

func TestListenDialReadWriteAndCaller(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	url, _ := control(t, false)
	home, phone := start(t, url, "home"), start(t, url, "phone")
	at, from := running(t, ctx, home), running(t, ctx, phone)
	listener, err := home.Listen(7447)
	if err != nil {
		t.Fatal(err)
	}
	got := make(chan net.Conn, 1)
	go func() {
		conn, err := listener.Accept()
		if err == nil {
			got <- conn
		}
	}()
	// The netmap naming the other node can arrive a moment after a node is running.
	var out net.Conn
	for out == nil {
		attempt, stop := context.WithTimeout(ctx, 5*time.Second)
		out, err = phone.Dial(attempt, net.JoinHostPort(at.Addresses[0], "7447"))
		stop()
		if ctx.Err() != nil {
			t.Fatal(err)
		}
	}
	defer out.Close()
	if _, err := out.Write([]byte("hello")); err != nil {
		t.Fatal(err)
	}
	var in net.Conn
	select {
	case in = <-got:
	case <-ctx.Done():
		t.Fatal("nothing was accepted")
	}
	defer in.Close()
	heard := make([]byte, 5)
	if _, err := io.ReadFull(in, heard); err != nil || string(heard) != "hello" {
		t.Fatalf("read %q, %v", heard, err)
	}
	caller, err := home.Caller(ctx, in)
	if err != nil {
		t.Fatal(err)
	}
	real, _, _ := net.SplitHostPort(caller.Address)
	if real != from.Addresses[0] || !strings.HasPrefix(caller.Name, "poolhouse-phone") {
		t.Fatalf("the caller was seen as %s %s", real, caller.Name)
	}
	_ = in.SetReadDeadline(time.Now().Add(100 * time.Millisecond))
	if _, err := in.Read(heard); err == nil || !isTimeout(err) {
		t.Fatalf("the deadline did not end the read: %v", err)
	}
	attempt, stop := context.WithTimeout(ctx, 10*time.Second)
	defer stop()
	if _, err := phone.Dial(attempt, "nobody.tail-scale.ts.net:7447"); err == nil || !strings.Contains(err.Error(), "not a device of this tailnet") {
		t.Fatalf("a name outside the tailnet was tried: %v", err)
	}
	number := Hold(listener)
	if err := Release(number); err != nil {
		t.Fatal(err)
	}
	if _, err := Held[net.Listener](number); err == nil {
		t.Fatal("a released handle is still held")
	}
}

func isTimeout(err error) bool {
	waited, ok := err.(net.Error)
	return ok && waited.Timeout()
}

func TestDialStaysOnTheTailnet(t *testing.T) {
	node := &Node{}
	for _, address := range []string{"127.0.0.1:80", "192.168.1.1:80", "example.com:443", "80"} {
		if _, err := node.Dial(context.Background(), address); err == nil {
			t.Errorf("%s was dialed", address)
		}
	}
}

// Runs last: the supplied list replaces the system's for the rest of the process.
func TestSuppliedInterfacesReplaceTheSystems(t *testing.T) {
	if err := SetInterfaces([]byte(`{"default":"wlan0","interfaces":[{"name":"wlan0","index":3,"mtu":1500,"up":true,
		"addresses":["10.0.2.16/24"]},{"name":"dummy0","index":4,"up":false,"addresses":[]}]}`)); err != nil {
		t.Fatal(err)
	}
	out, err := Interfaces()
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{`"name":"wlan0"`, `"10.0.2.16/24"`, `"name":"dummy0"`} {
		if !strings.Contains(string(out), want) {
			t.Errorf("%s is missing from %s", want, out)
		}
	}
}
