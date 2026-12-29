package tail

import (
	"encoding/json"
	"fmt"
	"net"
	"net/netip"
	"sync/atomic"

	"tailscale.com/net/netmon"
)

// Android refuses an app the netlink socket Go lists interfaces with (tailscale issue 17311), so the app lists them and hands
// the list over, again whenever the network changes.

type hostInterfaces struct {
	Default    string          `json:"default"`
	Interfaces []hostInterface `json:"interfaces"`
}

type hostInterface struct {
	Name         string   `json:"name"`
	Index        int      `json:"index"`
	MTU          int      `json:"mtu"`
	Up           bool     `json:"up"`
	Loopback     bool     `json:"loopback"`
	PointToPoint bool     `json:"point_to_point"`
	Multicast    bool     `json:"multicast"`
	Addresses    []string `json:"addresses"`
}

var supplied atomic.Pointer[[]netmon.Interface]

// SetInterfaces takes the host's list of interfaces (JSON) in place of the system's, from before a node starts.
func SetInterfaces(text []byte) error {
	var given hostInterfaces
	if err := json.Unmarshal(text, &given); err != nil {
		return fmt.Errorf("the interfaces are one JSON object: %w", err)
	}
	list, err := given.netmon()
	if err != nil {
		return err
	}
	supplied.Store(&list)
	netmon.RegisterInterfaceGetter(func() ([]netmon.Interface, error) { return *supplied.Load(), nil })
	setDefaultRoute(given.Default)
	return nil
}

func (given hostInterfaces) netmon() ([]netmon.Interface, error) {
	list := make([]netmon.Interface, 0, len(given.Interfaces))
	for _, one := range given.Interfaces {
		if one.Name == "" {
			return nil, fmt.Errorf("an interface has no name")
		}
		var flags net.Flags
		for flag, set := range map[net.Flags]bool{net.FlagUp: one.Up, net.FlagRunning: one.Up, net.FlagLoopback: one.Loopback,
			net.FlagPointToPoint: one.PointToPoint, net.FlagMulticast: one.Multicast} {
			if set {
				flags |= flag
			}
		}
		// Never nil: a nil list would make netmon ask the system, which is what Android refuses.
		addresses := make([]net.Addr, 0, len(one.Addresses))
		for _, text := range one.Addresses {
			prefix, err := netip.ParsePrefix(text)
			if err != nil {
				return nil, fmt.Errorf("%q is not an address and a prefix length", text)
			}
			ip := prefix.Addr().WithZone("")
			addresses = append(addresses, &net.IPNet{IP: ip.AsSlice(), Mask: net.CIDRMask(prefix.Bits(), ip.BitLen())})
		}
		list = append(list, netmon.Interface{
			Interface: &net.Interface{Name: one.Name, Index: one.Index, MTU: one.MTU, Flags: flags},
			AltAddrs:  addresses,
		})
	}
	return list, nil
}

// Interfaces is the list Tailscale's network monitor works from, as JSON.
func Interfaces() ([]byte, error) {
	list, err := netmon.GetInterfaceList()
	if err != nil {
		return nil, fmt.Errorf("the interfaces could not be listed: %w", err)
	}
	out := hostInterfaces{Interfaces: make([]hostInterface, 0, len(list))}
	for _, one := range list {
		addresses, err := one.Addrs()
		if err != nil {
			return nil, fmt.Errorf("the addresses of %s could not be listed: %w", one.Name, err)
		}
		shown := hostInterface{Name: one.Name, Index: one.Index, MTU: one.MTU, Up: one.IsUp(), Loopback: one.IsLoopback(),
			PointToPoint: one.Flags&net.FlagPointToPoint != 0, Multicast: one.Flags&net.FlagMulticast != 0}
		for _, address := range addresses {
			shown.Addresses = append(shown.Addresses, address.String())
		}
		out.Interfaces = append(out.Interfaces, shown)
	}
	return json.Marshal(out)
}
