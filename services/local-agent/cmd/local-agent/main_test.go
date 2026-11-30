package main

import (
	"bufio"
	"context"
	"encoding/json"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
)

func TestTokenStdinAndParentDeathWatchdog(t *testing.T) {
	tmpDir := t.TempDir()
	binPath := filepath.Join(tmpDir, "local-agent-test.exe")
	buildCmd := exec.Command("go", "build", "-o", binPath, ".")
	if out, err := buildCmd.CombinedOutput(); err != nil {
		t.Fatalf("go build failed: %v\n%s", err, string(out))
	}

	dataDir := filepath.Join(tmpDir, "data")
	token := "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

	cmd := exec.Command(binPath, "--grpc-addr", "127.0.0.1:0", "--ws-addr", "127.0.0.1:0", "--data-dir", dataDir, "--token-stdin")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatalf("stdin pipe: %v", err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatalf("stdout pipe: %v", err)
	}

	if err := cmd.Start(); err != nil {
		t.Fatalf("start child: %v", err)
	}
	defer func() {
		if cmd.Process != nil {
			_ = cmd.Process.Kill()
		}
	}()

	if _, err := stdin.Write([]byte(token + "\n")); err != nil {
		t.Fatalf("write token to stdin: %v", err)
	}

	scanner := bufio.NewScanner(stdout)
	var ready map[string]any
	doneRead := make(chan struct{})
	go func() {
		defer close(doneRead)
		for scanner.Scan() {
			var parsed map[string]any
			if err := json.Unmarshal(scanner.Bytes(), &parsed); err == nil && parsed["event"] == "ready" {
				ready = parsed
				return
			}
		}
	}()

	select {
	case <-doneRead:
	case <-time.After(10 * time.Second):
		t.Fatalf("timed out waiting for ready JSON")
	}

	if ready == nil {
		t.Fatalf("ready event not received")
	}
	if _, hasToken := ready["token"]; hasToken {
		t.Fatalf("ready JSON must NOT echo stdin-supplied token")
	}
	if ready["token_source"] != "stdin" {
		t.Fatalf("expected token_source=stdin, got %v", ready["token_source"])
	}

	grpcAddr, _ := ready["grpc_addr"].(string)
	conn, err := grpc.NewClient(grpcAddr, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("grpc dial: %v", err)
	}
	defer conn.Close()

	client := versusv1.NewLocalAgentServiceClient(conn)
	ctx := metadata.NewOutgoingContext(context.Background(), metadata.Pairs("authorization", "Bearer "+token))
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	specs, err := client.GetSystemSpecs(ctx, &versusv1.GetSystemSpecsRequest{})
	if err != nil {
		t.Fatalf("GetSystemSpecs failed with stdin token: %v", err)
	}
	if specs.GetCpuCores() <= 0 {
		t.Fatalf("expected cpu_cores > 0, got %d", specs.GetCpuCores())
	}

	// Closing stdin must trigger parent-death shutdown cleanly with code 0.
	conn.Close()
	_ = stdin.Close()

	waitCh := make(chan error, 1)
	go func() { waitCh <- cmd.Wait() }()
	select {
	case waitErr := <-waitCh:
		if waitErr != nil {
			t.Fatalf("expected clean exit code 0 after stdin EOF, got %v", waitErr)
		}
	case <-time.After(5 * time.Second):
		t.Fatalf("child did not exit within 5s after stdin EOF")
	}
}

func TestRejectsCLITokenFlag(t *testing.T) {
	tmpDir := t.TempDir()
	binPath := filepath.Join(tmpDir, "local-agent-test.exe")
	buildCmd := exec.Command("go", "build", "-o", binPath, ".")
	if out, err := buildCmd.CombinedOutput(); err != nil {
		t.Fatalf("go build failed: %v\n%s", err, string(out))
	}

	cmd := exec.Command(binPath, "--token=shouldfail")
	out, err := cmd.CombinedOutput()
	if err == nil {
		t.Fatalf("expected non-zero exit when passing removed --token CLI flag")
	}
	if !strings.Contains(string(out), "flag provided but not defined") {
		t.Fatalf("unexpected error output: %s", string(out))
	}
}
