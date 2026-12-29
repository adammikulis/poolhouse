//go:build !android

package tail

// setDefaultRoute does nothing where Tailscale reads the routes itself.
func setDefaultRoute(string) {}
