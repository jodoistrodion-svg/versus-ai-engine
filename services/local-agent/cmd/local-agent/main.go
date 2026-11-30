package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/versus-ai/versus/services/local-agent/internal/config"
	"github.com/versus-ai/versus/services/local-agent/internal/server"
)

func main() {
	envTokenProvided := strings.TrimSpace(os.Getenv("VERSUS_AGENT_TOKEN")) != ""
	cfg, err := config.LoadFromEnv()
	if err != nil {
		log.Fatalf("load config: %v", err)
	}

	var tokenStdin bool
	flag.StringVar(&cfg.GRPCAddr, "grpc-addr", cfg.GRPCAddr, "loopback address for gRPC server (e.g. 127.0.0.1:50051 or 127.0.0.1:0)")
	flag.StringVar(&cfg.WSAddr, "ws-addr", cfg.WSAddr, "loopback address for WebSocket/HTTP server (e.g. 127.0.0.1:50052 or 127.0.0.1:0)")
	flag.StringVar(&cfg.DataDir, "data-dir", cfg.DataDir, "directory for local SQLite WAL DB and local state")
	flag.BoolVar(&tokenStdin, "token-stdin", false, "read session bearer token from first line of stdin and shut down on stdin EOF")
	flag.Parse()

	parentGoneCh := make(chan struct{})
	if tokenStdin {
		reader := bufio.NewReader(os.Stdin)
		line, readErr := reader.ReadString('\n')
		if readErr != nil && readErr != io.EOF {
			log.Fatalf("read token from stdin: %v", readErr)
		}
		raw := strings.TrimSpace(line)
		token := raw
		if strings.HasPrefix(raw, "{") {
			var payload struct {
				Token string `json:"token"`
			}
			if unmErr := json.Unmarshal([]byte(raw), &payload); unmErr != nil {
				log.Fatalf("invalid json token payload on stdin: %v", unmErr)
			}
			token = strings.TrimSpace(payload.Token)
		}
		if len(token) < 16 {
			log.Fatalf("token from stdin must be at least 16 characters")
		}
		cfg.Token = token

		// Parent-death watchdog: OS closes stdin pipe if Main dies hard.
		go func() {
			_, _ = io.Copy(io.Discard, reader)
			close(parentGoneCh)
		}()
	}

	tokenSource := "auto"
	if tokenStdin {
		tokenSource = "stdin"
	} else if envTokenProvided {
		tokenSource = "env"
	}

	rt, err := server.Start(cfg)
	if err != nil {
		log.Fatalf("start local-agent: %v", err)
	}

	readyPayload := map[string]any{
		"event":        "ready",
		"service":      "versus-local-agent",
		"version":      cfg.Version,
		"pid":          os.Getpid(),
		"grpc_addr":    rt.GRPCAddr(),
		"ws_addr":      rt.WSAddr(),
		"ws_url":       fmt.Sprintf("ws://%s/ws", rt.WSAddr()),
		"token_source": tokenSource,
	}
	if tokenSource == "auto" {
		readyPayload["token"] = rt.Token()
	}
	readyLine, _ := json.Marshal(readyPayload)
	fmt.Println(string(readyLine))

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)

	select {
	case sig := <-sigCh:
		log.Printf("received signal %v, shutting down...", sig)
	case <-parentGoneCh:
		log.Printf("stdin closed (parent exited), shutting down...")
	case serveErr := <-rt.Errors():
		log.Printf("server error: %v", serveErr)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if err := rt.Stop(ctx); err != nil {
		log.Printf("shutdown error: %v", err)
	}
}
