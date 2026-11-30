package config

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
)

const DefaultVersion = "3.0.0-phase1"

// Config holds validated runtime configuration for the Local Desktop Agent.
type Config struct {
	GRPCAddr string
	WSAddr   string
	DataDir  string
	Token    string
	Version  string
}

// Validate ensures addresses stay strictly bound to loopback and required fields exist.
func (c *Config) Validate() error {
	if err := validateLoopbackAddr("grpc_addr", c.GRPCAddr); err != nil {
		return err
	}
	if err := validateLoopbackAddr("ws_addr", c.WSAddr); err != nil {
		return err
	}
	if strings.TrimSpace(c.DataDir) == "" {
		return errors.New("data_dir must not be empty")
	}
	if len(strings.TrimSpace(c.Token)) < 16 {
		return errors.New("session token must be at least 16 characters")
	}
	return nil
}

// LoadFromEnv loads configuration with safe loopback defaults and auto-generated session token.
func LoadFromEnv() (Config, error) {
	grpcAddr := envOrDefault("VERSUS_AGENT_GRPC_ADDR", "127.0.0.1:50051")
	wsAddr := envOrDefault("VERSUS_AGENT_WS_ADDR", "127.0.0.1:50052")
	version := envOrDefault("VERSUS_AGENT_VERSION", DefaultVersion)

	dataDir := strings.TrimSpace(os.Getenv("VERSUS_AGENT_DATA_DIR"))
	if dataDir == "" {
		cfgBase, err := os.UserConfigDir()
		if err != nil {
			return Config{}, fmt.Errorf("resolve user config dir: %w", err)
		}
		dataDir = filepath.Join(cfgBase, "VersusAI", "local-agent")
	}

	token := strings.TrimSpace(os.Getenv("VERSUS_AGENT_TOKEN"))
	if token == "" {
		generated, err := GenerateSessionToken()
		if err != nil {
			return Config{}, fmt.Errorf("generate session token: %w", err)
		}
		token = generated
	}

	cfg := Config{
		GRPCAddr: grpcAddr,
		WSAddr:   wsAddr,
		DataDir:  dataDir,
		Token:    token,
		Version:  version,
	}
	if err := cfg.Validate(); err != nil {
		return Config{}, err
	}
	return cfg, nil
}

// GenerateSessionToken returns a 256-bit cryptographically random hex token.
func GenerateSessionToken() (string, error) {
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}

func validateLoopbackAddr(name, addr string) error {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("%s invalid host:port %q: %w", name, addr, err)
	}
	if strings.EqualFold(host, "localhost") {
		return nil
	}
	ip := net.ParseIP(host)
	if ip == nil || !ip.IsLoopback() {
		return fmt.Errorf("%s must bind to a loopback interface (got %q)", name, host)
	}
	return nil
}

func envOrDefault(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}
