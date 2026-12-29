// Command testcontrol is a control server and relay on loopback for tests that run Poolhouse's Tailscale node in other processes.
// It prints one line, `{"url": ..., "auth_key": ...}`, and ends when its input closes. No account, nothing leaves the machine.
package main

import (
	"crypto/tls"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"context"

	"tailscale.com/derp/derpserver"
	"tailscale.com/net/stunserver"
	"tailscale.com/tailcfg"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

const authKey = "tskey-poolhouse-test"

func must(err error) {
	if err != nil {
		panic(err)
	}
}

func main() {
	stun := stunserver.New(context.Background())
	must(stun.Listen("127.0.0.1:0"))
	go func() { _ = stun.Serve() }()

	relay := derpserver.New(key.NewNode(), logger.Discard)
	derp := httptest.NewUnstartedServer(derpserver.Handler(relay))
	derp.Config.TLSNextProto = map[string]func(*http.Server, *tls.Conn, http.Handler){}
	derp.StartTLS()

	control := &testcontrol.Server{
		DERPMap: &tailcfg.DERPMap{Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{1: {RegionID: 1, RegionCode: "test",
			Nodes: []*tailcfg.DERPNode{{Name: "t1", RegionID: 1, HostName: "127.0.0.1", IPv4: "127.0.0.1", IPv6: "none",
				STUNPort: stun.LocalAddr().(*net.UDPAddr).Port, DERPPort: derp.Listener.Addr().(*net.TCPAddr).Port,
				InsecureForTests: true, STUNTestIP: "127.0.0.1"}}}}},
		DNSConfig:      &tailcfg.DNSConfig{Proxied: true},
		MagicDNSDomain: "tail-scale.ts.net",
		Logf:           logger.Discard,
		RequireAuthKey: authKey, // any other key, or none, is refused
	}
	control.HTTPTestServer = httptest.NewServer(control)
	must(json.NewEncoder(os.Stdout).Encode(map[string]string{"url": control.HTTPTestServer.URL, "auth_key": authKey}))
	_, _ = io.Copy(io.Discard, os.Stdin)
}
