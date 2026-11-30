package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/versus-ai/versus/services/cloud-gateway/internal/config"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/server"
)

func main() {
	cfg, err := config.LoadFromEnv()
	if err != nil {
		log.Fatalf("load gateway config: %v", err)
	}

	flag.StringVar(&cfg.GRPCAddr, "grpc-addr", cfg.GRPCAddr, "gRPC listen address")
	flag.StringVar(&cfg.HTTPAddr, "http-addr", cfg.HTTPAddr, "HTTP/WebSocket edge listen address")
	flag.StringVar(&cfg.FederationURL, "federation-url", cfg.FederationURL, "internal localhost Python LLM Federation base URL")
	flag.StringVar(&cfg.SearXNGURL, "searxng-url", cfg.SearXNGURL, "SearXNG JSON API base URL")
	flag.StringVar(&cfg.PostgresDSN, "postgres-dsn", cfg.PostgresDSN, "PostgreSQL connection string")
	flag.Parse()

	rt, err := server.Start(cfg)
	if err != nil {
		log.Fatalf("start cloud-gateway: %v", err)
	}

	readyLine, _ := json.Marshal(map[string]any{
		"event":          "ready",
		"service":        "versus-cloud-gateway",
		"version":        cfg.Version,
		"pid":            os.Getpid(),
		"grpc_addr":      rt.GRPCAddr(),
		"http_addr":      rt.HTTPAddr(),
		"federation_url": cfg.FederationURL,
	})
	fmt.Println(string(readyLine))

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	select {
	case sig := <-sigCh:
		log.Printf("received signal %v, shutting down cloud-gateway...", sig)
	case serveErr := <-rt.Errors():
		log.Printf("cloud-gateway error: %v", serveErr)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := rt.Stop(ctx); err != nil {
		log.Printf("cloud-gateway shutdown error: %v", err)
	}
}
