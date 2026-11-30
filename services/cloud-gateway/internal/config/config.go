package config

import (
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"strings"
	"time"
)

const DefaultVersion = "3.0.0-phase1"

// Config holds runtime configuration for the Go Cloud API/Auth/Sync Gateway.
type Config struct {
	GRPCAddr              string
	HTTPAddr              string
	FederationURL         string
	SearXNGURL            string
	PostgresDSN           string
	JWTSecretSeedHex      string
	GoogleClientID        string
	GoogleClientSecret    string
	GoogleRedirectURI     string
	GoogleAuthURL         string
	GoogleTokenURL        string
	GoogleJWKSURL         string
	InternalSecret        string
	AllowRemoteFederation bool
	FederationTimeout     time.Duration
	Version               string
}

func LoadFromEnv() (Config, error) {
	timeoutSec := 60 * time.Second
	cfg := Config{
		GRPCAddr:              envOrDefault("VERSUS_GATEWAY_GRPC_ADDR", "127.0.0.1:50061"),
		HTTPAddr:              envOrDefault("VERSUS_GATEWAY_HTTP_ADDR", "127.0.0.1:50062"),
		FederationURL:         strings.TrimRight(envOrDefault("VERSUS_FEDERATION_URL", "http://127.0.0.1:8000"), "/"),
		SearXNGURL:            strings.TrimRight(envOrDefault("VERSUS_SEARXNG_URL", "http://127.0.0.1:8899"), "/"),
		PostgresDSN:           envOrDefault("VERSUS_POSTGRES_DSN", "postgres://postgres@127.0.0.1:5432/versus_cloud?sslmode=disable"),
		JWTSecretSeedHex:      strings.TrimSpace(os.Getenv("VERSUS_JWT_ED25519_SEED_HEX")),
		GoogleClientID:        strings.TrimSpace(os.Getenv("GOOGLE_CLIENT_ID")),
		GoogleClientSecret:    strings.TrimSpace(os.Getenv("GOOGLE_CLIENT_SECRET")),
		GoogleRedirectURI:     strings.TrimSpace(os.Getenv("GOOGLE_REDIRECT_URI")),
		GoogleAuthURL:         strings.TrimSpace(os.Getenv("VERSUS_GOOGLE_AUTH_URL")),
		GoogleTokenURL:        strings.TrimSpace(os.Getenv("VERSUS_GOOGLE_TOKEN_URL")),
		GoogleJWKSURL:         strings.TrimSpace(os.Getenv("VERSUS_GOOGLE_JWKS_URL")),
		InternalSecret:        strings.TrimSpace(os.Getenv("VERSUS_INTERNAL_FEDERATION_SECRET")),
		AllowRemoteFederation: strings.EqualFold(strings.TrimSpace(os.Getenv("VERSUS_ALLOW_REMOTE_FEDERATION")), "1"),
		FederationTimeout:     timeoutSec,
		Version:               envOrDefault("VERSUS_GATEWAY_VERSION", DefaultVersion),
	}
	if err := cfg.Validate(); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

func (c *Config) Validate() error {
	if _, _, err := net.SplitHostPort(c.GRPCAddr); err != nil {
		return fmt.Errorf("invalid grpc_addr %q: %w", c.GRPCAddr, err)
	}
	if _, _, err := net.SplitHostPort(c.HTTPAddr); err != nil {
		return fmt.Errorf("invalid http_addr %q: %w", c.HTTPAddr, err)
	}
	u, err := url.Parse(c.FederationURL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return fmt.Errorf("invalid federation_url %q", c.FederationURL)
	}
	if !c.AllowRemoteFederation {
		host := strings.ToLower(u.Hostname())
		ip := net.ParseIP(host)
		if host != "localhost" && (ip == nil || !ip.IsLoopback()) {
			return fmt.Errorf("federation_url must point to localhost/loopback (got %q)", host)
		}
	}
	pgDSN := strings.TrimSpace(c.PostgresDSN)
	if !strings.HasPrefix(pgDSN, "postgres://") && !strings.HasPrefix(pgDSN, "postgresql://") {
		return errors.New("postgres_dsn must use postgres:// or postgresql:// scheme")
	}
	if c.FederationTimeout <= 0 {
		return errors.New("federation_timeout must be positive")
	}
	return nil
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}
