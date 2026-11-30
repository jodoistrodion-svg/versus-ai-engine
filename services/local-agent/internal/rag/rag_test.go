package rag

import (
	"bytes"
	"context"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

var (
	liveEmbOnce     sync.Once
	liveEmbErr      error
	liveEmbEndpoint string
	liveEmbCmd      *exec.Cmd
)

func TestMain(m *testing.M) {
	code := m.Run()
	if liveEmbCmd != nil && liveEmbCmd.Process != nil {
		_ = liveEmbCmd.Process.Kill()
	}
	os.Exit(code)
}

func ensureLiveEmbeddingSource(t *testing.T) {
	t.Helper()
	if strings.TrimSpace(os.Getenv("VERSUS_EMBEDDINGS_URL")) != "" ||
		strings.TrimSpace(os.Getenv("GEMINI_API_KEY")) != "" ||
		strings.TrimSpace(os.Getenv("OPENROUTER_API_KEY")) != "" {
		return
	}

	liveEmbOnce.Do(func() {
		repoRoot, err := filepath.Abs(filepath.Join("..", "..", "..", ".."))
		if err != nil {
			liveEmbErr = err
			return
		}
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			liveEmbErr = err
			return
		}
		port := ln.Addr().(*net.TCPAddr).Port
		_ = ln.Close()

		cmd := exec.Command("python", "-m", "uvicorn", "versus_ai_engine.server:app",
			"--host", "127.0.0.1", "--port", fmt.Sprintf("%d", port), "--log-level", "warning")
		cmd.Dir = repoRoot
		if err := cmd.Start(); err != nil {
			liveEmbErr = fmt.Errorf("start python embeddings bridge: %w", err)
			return
		}
		liveEmbCmd = cmd
		go func() {
			_ = cmd.Wait()
		}()

		baseURL := fmt.Sprintf("http://127.0.0.1:%d", port)
		client := &http.Client{Timeout: 2 * time.Second}
		deadline := time.Now().Add(45 * time.Second)
		ready := false
		for time.Now().Before(deadline) {
			resp, reqErr := client.Get(baseURL + "/health")
			if reqErr == nil {
				_ = resp.Body.Close()
				if resp.StatusCode == http.StatusOK {
					ready = true
					break
				}
			}
			time.Sleep(250 * time.Millisecond)
		}
		if !ready {
			_ = cmd.Process.Kill()
			liveEmbCmd = nil
			liveEmbErr = fmt.Errorf("timed out waiting for %s/health", baseURL)
			return
		}
		liveEmbEndpoint = baseURL + "/v1/embeddings"
	})

	if liveEmbErr != nil {
		t.Fatalf("live embedding bootstrap failed: %v", liveEmbErr)
	}
	if liveEmbEndpoint != "" {
		t.Setenv("VERSUS_EMBEDDINGS_URL", liveEmbEndpoint)
	}
}

func openTestEnv(t *testing.T) (*storage.Store, *secrets.Vault, *events.Hub, *Manager) {
	t.Helper()
	ensureLiveEmbeddingSource(t)
	tmpDir := t.TempDir()
	dbPath := filepath.Join(tmpDir, "rag_test.db")
	store, err := storage.Open(dbPath)
	if err != nil {
		t.Fatalf("storage.Open: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })

	vault, err := secrets.NewVault(store, tmpDir)
	if err != nil {
		t.Fatalf("secrets.NewVault: %v", err)
	}
	hub := events.NewHub()
	emb := NewLiveSemanticEmbedder(vault)
	mgr := NewManager(store, hub, emb)
	t.Cleanup(func() { mgr.Close() })
	return store, vault, hub, mgr
}

func TestGitignoreAndChunker(t *testing.T) {
	wsDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(wsDir, ".gitignore"), []byte(`
# ignore build logs and secret folder
*.log
!important.log
secret_dir/
/root_only.txt
`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(wsDir, "secret_dir"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(wsDir, "sub", "node_modules", "pkg"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(wsDir, ".git"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, ".git", "HEAD"), []byte("ref: refs/heads/main\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "sub", "node_modules", "pkg", "index.js"), []byte("module.exports = 1;\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "secret_dir", "keys.txt"), []byte("hidden\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "debug.log"), []byte("ignored log\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "important.log"), []byte("kept via negation\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "root_only.txt"), []byte("ignored at root\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "sub", "root_only.txt"), []byte("allowed in subdir\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "oversized.txt"), bytes.Repeat([]byte("A"), MaxIndexableFileSize+1024), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "blob.dat"), []byte{0x41, 0x00, 0x42, 0x43}, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wsDir, "image.png"), []byte("not-actually-png-text"), 0o600); err != nil {
		t.Fatal(err)
	}

	snap, err := snapshotTree(wsDir)
	if err != nil {
		t.Fatalf("snapshotTree: %v", err)
	}
	mustAbsent := []string{".git/HEAD", "sub/node_modules/pkg/index.js", "secret_dir/keys.txt", "debug.log", "root_only.txt", "oversized.txt", "image.png"}
	for _, k := range mustAbsent {
		if _, ok := snap[k]; ok {
			t.Fatalf("expected %s to be excluded, got present", k)
		}
	}
	if _, ok := snap["important.log"]; !ok {
		t.Fatalf("expected !important.log negation to be included")
	}
	if _, ok := snap["sub/root_only.txt"]; !ok {
		t.Fatalf("expected sub/root_only.txt to be included (anchored /root_only.txt)")
	}

	rawGo := `package auth

type TokenIssuer struct {
	Secret []byte
}

func (ti *TokenIssuer) IssueAccessToken(userID string) string {
	return "jwt-" + userID
}

func VerifySignature(token string) bool {
	return len(token) > 4
}
`
	chunks := ChunkFile("internal/auth/issuer.go", rawGo)
	if len(chunks) < 3 {
		t.Fatalf("expected >= 3 semantic chunks for Go file, got %d", len(chunks))
	}
	var foundIssue bool
	for _, ch := range chunks {
		if ch.SymbolName == "IssueAccessToken" && ch.Language == "go" && ch.StartLine >= 6 && ch.EndLine >= ch.StartLine {
			foundIssue = true
		}
	}
	if !foundIssue {
		t.Fatalf("expected chunk for IssueAccessToken symbol, got %+v", chunks)
	}
}

func TestHybridRRFSearchWithRealSemanticEmbeddings(t *testing.T) {
	store, _, _, mgr := openTestEnv(t)
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()

	wsDir := t.TempDir()
	files := map[string]string{
		"billing/invoice_engine.go": `package billing

// ReconcileMonthlyLedger calculates customer invoice totals and overdue late fee penalties.
func ReconcileMonthlyLedger(accountID string, cents int64) int64 {
	const MAGIC_LEDGER_FEE_CODE = "FEE_9912"
	if cents <= 0 {
		return 0
	}
	return cents + 250
}
`,
		"crypto/key_rotation.go": `package crypto

// RotateEd25519Keypair replaces expired signing keys and revokes stale refresh tokens.
func RotateEd25519Keypair(keyID string) string {
	const CRYPTO_MAGIC_ROTATE_TOKEN = "ROT_8821"
	return keyID + ":" + CRYPTO_MAGIC_ROTATE_TOKEN
}
`,
		"docs/architecture.md": `# Session Lifecycle Overview

Users authenticate with Google OAuth 2.0 PKCE and receive short-lived access tokens paired with rotating refresh tokens stored in OS Keychain.
`,
	}
	for rel, content := range files {
		full := filepath.Join(wsDir, filepath.FromSlash(rel))
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	ws, err := store.RegisterWorkspace(ctx, "rag-live-ws", wsDir, true)
	if err != nil {
		t.Fatalf("RegisterWorkspace: %v", err)
	}

	var updates []string
	st, err := mgr.IndexWorkspace(ctx, ws.Id, true, func(ev *versusv1.RagIndexProgress) {
		updates = append(updates, ev.GetState())
	})
	if err != nil {
		t.Fatalf("IndexWorkspace failed: %v", err)
	}
	if st.GetState() != "READY" || st.GetIndexedFiles() != 3 || st.GetIndexedChunks() < 3 {
		t.Fatalf("unexpected RAG status: %+v", st)
	}
	if len(updates) < 2 || updates[len(updates)-1] != "READY" {
		t.Fatalf("expected progress events ending in READY, got %v", updates)
	}

	// Verify real L2-normalized semantic embeddings were cached in SQLite.
	var cacheCount int
	var embModel string
	var embBytes []byte
	if err := store.DB().QueryRow(`SELECT COUNT(*), MIN(model), MIN(vector_blob) FROM rag_embedding_cache`).Scan(&cacheCount, &embModel, &embBytes); err != nil {
		t.Fatalf("query rag_embedding_cache: %v", err)
	}
	if cacheCount < 3 || embModel == "" || len(embBytes) < 128*4 {
		t.Fatalf("expected real semantic vectors cached, got count=%d model=%q bytes=%d", cacheCount, embModel, len(embBytes))
	}
	vec := DecodeVector(embBytes)
	if norm := CosineSimilarity(vec, vec); norm < 0.98 || norm > 1.02 {
		t.Fatalf("expected unit-normalized vector (cosine(v,v)~=1.0), got %f", norm)
	}

	// Exact symbol/constant lookup (hits FTS5 BM25 + RRF).
	symResp, err := mgr.Query(ctx, ws.Id, "ReconcileMonthlyLedger FEE_9912", 3)
	if err != nil {
		t.Fatalf("Query exact symbol: %v", err)
	}
	symChunks := symResp.GetChunks()
	if len(symChunks) == 0 || symChunks[0].GetFilePath() != "billing/invoice_engine.go" {
		t.Fatalf("expected billing/invoice_engine.go as #1 for exact symbol query, got %+v", symChunks)
	}
	if symChunks[0].GetBm25Score() <= 0 || symChunks[0].GetVectorScore() <= 0 || symChunks[0].GetScore() <= 0 {
		t.Fatalf("expected positive bm25Score, vectorScore, and RRF score; got %+v", symChunks[0])
	}

	// Paraphrased semantic query with zero shared identifier tokens with RotateEd25519Keypair.
	semResp, err := mgr.Query(ctx, ws.Id, "replacing expired asymmetric cryptographic credentials", 3)
	if err != nil {
		t.Fatalf("Query semantic: %v", err)
	}
	semChunks := semResp.GetChunks()
	if len(semChunks) == 0 {
		t.Fatal("expected semantic query chunks, got 0")
	}
	if !strings.Contains(semChunks[0].GetFilePath(), "key_rotation.go") && (len(semChunks) < 2 || !strings.Contains(semChunks[1].GetFilePath(), "key_rotation.go")) {
		t.Fatalf("expected key_rotation.go in top-2 semantic matches, got %+v", semChunks)
	}
}

func TestFileWatcherDebounceAndIncrementalReindex(t *testing.T) {
	store, _, _, mgr := openTestEnv(t)
	mgr.SetTimingForTest(30*time.Millisecond, 120*time.Millisecond)

	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()

	wsDir := t.TempDir()
	targetFile := filepath.Join(wsDir, "service.go")
	if err := os.WriteFile(targetFile, []byte("package app\n\nfunc InitialFunc() string { return \"v1\" }\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	ws, err := store.RegisterWorkspace(ctx, "watch-ws", wsDir, true)
	if err != nil {
		t.Fatalf("RegisterWorkspace: %v", err)
	}
	if _, err := mgr.IndexWorkspace(ctx, ws.Id, true, nil); err != nil {
		t.Fatalf("initial IndexWorkspace: %v", err)
	}
	mgr.StartWatcher(ws.Id, wsDir)
	if !mgr.IsWatcherActive(ws.Id) {
		t.Fatal("expected watcher active")
	}

	runsBefore := mgr.IndexRunCount()
	// 5 rapid saves inside debounce window should coalesce into 1 incremental run.
	for i := 1; i <= 5; i++ {
		body := "package app\n\nfunc UpdatedCoalescedSymbol() string { return \"MARKER_COALESCED_5X\" }\n"
		if err := os.WriteFile(targetFile, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		time.Sleep(15 * time.Millisecond)
	}

	deadline := time.Now().Add(8 * time.Second)
	var found bool
	for time.Now().Before(deadline) {
		resp, err := mgr.Query(ctx, ws.Id, "UpdatedCoalescedSymbol", 3)
		if err == nil && len(resp.GetChunks()) > 0 && strings.Contains(resp.GetChunks()[0].GetContent(), "MARKER_COALESCED_5X") {
			found = true
			break
		}
		time.Sleep(80 * time.Millisecond)
	}
	if !found {
		t.Fatalf("expected debounced watcher to index UpdatedCoalescedSymbol; runs=%d", mgr.IndexRunCount()-runsBefore)
	}
	runsAfterBurst := mgr.IndexRunCount() - runsBefore
	if runsAfterBurst > 2 {
		t.Fatalf("expected rapid 5x saves to debounce into <=2 index runs, got %d", runsAfterBurst)
	}

	// Deleting the file must prune stale chunks & FTS rows.
	if err := os.Remove(targetFile); err != nil {
		t.Fatal(err)
	}
	deadline = time.Now().Add(6 * time.Second)
	for time.Now().Before(deadline) {
		st, err := mgr.GetStatus(ctx, ws.Id)
		if err == nil && st.GetIndexedFiles() == 0 {
			break
		}
		time.Sleep(80 * time.Millisecond)
	}
	afterDelResp, err := mgr.Query(ctx, ws.Id, "UpdatedCoalescedSymbol", 5)
	if err != nil {
		t.Fatalf("Query after delete: %v", err)
	}
	if len(afterDelResp.GetChunks()) != 0 {
		t.Fatalf("expected deleted file chunks to be purged, still found %d", len(afterDelResp.GetChunks()))
	}
}
