package browser

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
)

var defaultBlockedLocalPorts = map[int]bool{
	8000:  true,
	8888:  true,
	8899:  true,
	5432:  true,
	6379:  true,
	50061: true,
	50062: true,
}

var blockedMetadataHosts = map[string]bool{
	"metadata":                 true,
	"metadata.google.internal": true,
	"metadata.goog":            true,
	"169.254.169.254":          true,
	"169.254.170.2":            true,
	"100.100.100.200":          true,
	"fd00:ec2::254":            true,
}

var (
	_, cloudMetaNet, _ = net.ParseCIDR("169.254.0.0/16")
	_, cgnatMetaNet, _ = net.ParseCIDR("100.64.0.0/10")
	_, awsV6MetaNet, _ = net.ParseCIDR("fd00:ec2::/32")
)

// ParseAllowedLoopbackEnv loads comma-separated loopback origins from VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS.
func ParseAllowedLoopbackEnv() map[string]bool {
	out := make(map[string]bool)
	raw := strings.TrimSpace(os.Getenv("VERSUS_BROWSER_ALLOW_LOOPBACK_ORIGINS"))
	if raw == "" {
		return out
	}
	for _, item := range strings.Split(raw, ",") {
		if norm := NormalizeOrigin(item); norm != "" {
			out[norm] = true
		}
	}
	return out
}

// NormalizeOrigin normalizes an http/https origin string to lowercase "scheme://host:port".
func NormalizeOrigin(raw string) string {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil {
		return ""
	}
	scheme := strings.ToLower(strings.TrimSpace(u.Scheme))
	if scheme != "http" && scheme != "https" {
		return ""
	}
	host := strings.ToLower(strings.TrimSpace(u.Hostname()))
	if host == "" {
		return ""
	}
	port := u.Port()
	if port == "" {
		if scheme == "https" {
			port = "443"
		} else {
			port = "80"
		}
	}
	return fmt.Sprintf("%s://%s:%s", scheme, host, port)
}

func effectivePort(u *url.URL) (int, error) {
	pStr := u.Port()
	if pStr == "" {
		if strings.EqualFold(u.Scheme, "https") {
			return 443, nil
		}
		return 80, nil
	}
	p, err := strconv.Atoi(pStr)
	if err != nil || p <= 0 || p > 65535 {
		return 0, fmt.Errorf("invalid port %q", pStr)
	}
	return p, nil
}

// ValidateTargetURL enforces scheme allowlist and SSRF protections against metadata/private/internal ports
// while leaving all public web domains completely unrestricted.
func ValidateTargetURL(rawURL string, extraBlockedPorts []int, allowedLoopbackOrigins map[string]bool) (*url.URL, error) {
	trimmed := strings.TrimSpace(rawURL)
	if trimmed == "" {
		return nil, errors.New("url is required")
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return nil, fmt.Errorf("invalid url: %w", err)
	}
	scheme := strings.ToLower(strings.TrimSpace(u.Scheme))
	if scheme != "http" && scheme != "https" {
		return nil, fmt.Errorf("scheme %q is not allowed (only http/https)", scheme)
	}
	host := strings.ToLower(strings.TrimSpace(u.Hostname()))
	if host == "" {
		return nil, errors.New("url host is required")
	}
	if blockedMetadataHosts[host] {
		return nil, fmt.Errorf("ssrf blocked metadata host %q", host)
	}

	port, err := effectivePort(u)
	if err != nil {
		return nil, err
	}

	portBlocked := defaultBlockedLocalPorts[port]
	if !portBlocked {
		for _, bp := range extraBlockedPorts {
			if bp > 0 && port == bp {
				portBlocked = true
				break
			}
		}
	}

	origin := NormalizeOrigin(trimmed)
	allowLoopback := origin != "" && allowedLoopbackOrigins != nil && allowedLoopbackOrigins[origin]

	if ip := net.ParseIP(host); ip != nil {
		if err := checkIP(ip, portBlocked, allowLoopback); err != nil {
			return nil, err
		}
		return u, nil
	}

	if host == "localhost" || strings.HasSuffix(host, ".localhost") || strings.HasSuffix(host, ".local") || strings.HasSuffix(host, ".internal") {
		if portBlocked {
			return nil, fmt.Errorf("ssrf blocked internal local port %d on host %q", port, host)
		}
		if !allowLoopback {
			return nil, fmt.Errorf("ssrf blocked local host %q", host)
		}
		return u, nil
	}

	lookupCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupIPAddr(lookupCtx, host)
	if err == nil && len(addrs) > 0 {
		for _, addr := range addrs {
			if err := checkIP(addr.IP, portBlocked, allowLoopback); err != nil {
				return nil, fmt.Errorf("resolved %s (%s): %w", host, addr.IP.String(), err)
			}
		}
	}

	return u, nil
}

func checkIP(ip net.IP, portBlocked, allowLoopback bool) error {
	if ip == nil {
		return errors.New("invalid empty IP")
	}
	if v4 := ip.To4(); v4 != nil {
		ip = v4
	}
	if (cloudMetaNet != nil && cloudMetaNet.Contains(ip)) ||
		(cgnatMetaNet != nil && cgnatMetaNet.Contains(ip)) ||
		(awsV6MetaNet != nil && awsV6MetaNet.Contains(ip)) {
		return fmt.Errorf("ssrf blocked cloud metadata/link-local IP %s", ip.String())
	}
	if ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified() {
		return fmt.Errorf("ssrf blocked non-routable IP %s", ip.String())
	}
	if ip.IsLoopback() {
		if portBlocked {
			return fmt.Errorf("ssrf blocked internal service port on loopback IP %s", ip.String())
		}
		if !allowLoopback {
			return fmt.Errorf("ssrf blocked loopback IP %s", ip.String())
		}
		return nil
	}
	if ip.IsPrivate() {
		return fmt.Errorf("ssrf blocked private network IP %s", ip.String())
	}
	return nil
}
