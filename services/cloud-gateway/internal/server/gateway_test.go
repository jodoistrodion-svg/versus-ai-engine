package server_test

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/config"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/server"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

const defaultTestPostgresDSN = "postgres://postgres@127.0.0.1:5432/versus_cloud?sslmode=disable"

func getTestPostgresDSN(t *testing.T) string {
	t.Helper()
	if dsn := strings.TrimSpace(os.Getenv("VERSUS_TEST_POSTGRES_DSN")); dsn != "" {
		return dsn
	}
	return defaultTestPostgresDSN
}

func issueTestBearerContext(t *testing.T, rt *server.Runtime, subject, email string) (context.Context, *versusv1.AuthTokenPair) {
	t.Helper()
	user, err := rt.Store().UpsertOAuthUser(context.Background(), "google", subject, email, email, "", nil)
	if err != nil {
		t.Fatalf("UpsertOAuthUser(%s): %v", email, err)
	}
	pair, err := rt.AuthService().IssueTokenPairForUser(context.Background(), user, "gateway-test")
	if err != nil {
		t.Fatalf("IssueTokenPairForUser(%s): %v", email, err)
	}
	authCtx := metadata.NewOutgoingContext(context.Background(), metadata.Pairs("authorization", "Bearer "+pair.GetAccessToken()))
	return authCtx, pair
}

func TestGatewayConfigEnforcesLocalhostFederationAndPostgres(t *testing.T) {
	cfg := config.Config{
		GRPCAddr:          "127.0.0.1:0",
		HTTPAddr:          "127.0.0.1:0",
		FederationURL:     "https://public-example.com:8000",
		PostgresDSN:       defaultTestPostgresDSN,
		FederationTimeout: 10 * time.Second,
	}
	if err := cfg.Validate(); err == nil {
		t.Fatal("expected non-loopback federation URL to be rejected by default")
	}

	cfg.AllowRemoteFederation = true
	if err := cfg.Validate(); err != nil {
		t.Fatalf("expected explicit AllowRemoteFederation=true to pass, got %v", err)
	}

	cfg.PostgresDSN = "sqlite://local.db"
	if err := cfg.Validate(); err == nil {
		t.Fatal("expected non-PostgreSQL DSN to be rejected")
	}
}

func freeLocalPort(t *testing.T) int {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("find free port: %v", err)
	}
	port := l.Addr().(*net.TCPAddr).Port
	_ = l.Close()
	return port
}

func repoRootFromTest(t *testing.T) string {
	t.Helper()
	_, filename, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatal("cannot resolve caller path")
	}
	return filepath.Clean(filepath.Join(filepath.Dir(filename), "..", "..", "..", ".."))
}

// TestCloudGatewayIntegrationWithLivePythonFederation boots the REAL Python versus_ai_engine
// FastAPI server and verifies strict JWT endpoint lockdown + authenticated gRPC, HTTP, WS, and multi-user sync.
func TestCloudGatewayIntegrationWithLivePythonFederation(t *testing.T) {
	repoRoot := repoRootFromTest(t)
	pyPort := freeLocalPort(t)
	fedURL := fmt.Sprintf("http://127.0.0.1:%d", pyPort)

	pythonBin := "python"
	if _, err := exec.LookPath(pythonBin); err != nil {
		pythonBin = "python3"
	}

	pyCtx, pyCancel := context.WithCancel(context.Background())
	cmd := exec.CommandContext(
		pyCtx,
		pythonBin,
		"-m", "uvicorn",
		"versus_ai_engine.server:app",
		"--host", "127.0.0.1",
		"--port", fmt.Sprintf("%d", pyPort),
		"--log-level", "warning",
	)
	cmd.Dir = repoRoot
	var pyOut strings.Builder
	cmd.Stdout = &pyOut
	cmd.Stderr = &pyOut

	if err := cmd.Start(); err != nil {
		t.Fatalf("failed to start live Python federation service: %v", err)
	}
	t.Cleanup(func() {
		pyCancel()
		if cmd.Process != nil {
			_ = cmd.Process.Kill()
		}
		_ = cmd.Wait()
	})

	ready := false
	deadline := time.Now().Add(45 * time.Second)
	for time.Now().Before(deadline) {
		resp, err := http.Get(fedURL + "/health")
		if err == nil {
			_ = resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				ready = true
				break
			}
		}
		time.Sleep(250 * time.Millisecond)
	}
	if !ready {
		t.Fatalf("live Python federation did not become healthy on %s; logs:\n%s", fedURL, pyOut.String())
	}

	rt, err := server.Start(config.Config{
		GRPCAddr:          "127.0.0.1:0",
		HTTPAddr:          "127.0.0.1:0",
		FederationURL:     fedURL,
		PostgresDSN:       getTestPostgresDSN(t),
		FederationTimeout: 15 * time.Second,
		Version:           "3.0.0-test",
	})
	if err != nil {
		t.Fatalf("start cloud-gateway: %v", err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = rt.Stop(ctx)
	})

	conn, err := grpc.NewClient(rt.GRPCAddr(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial gateway grpc: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	client := versusv1.NewCloudGatewayServiceClient(conn)

	// 1. Unauthenticated endpoints: /health & /healthz remain public, ALL protected HTTP/WS/gRPC reject 401/Unauthenticated!
	unauthCtx, unauthCancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer unauthCancel()

	healthResp, err := client.Health(unauthCtx, &versusv1.HealthRequest{})
	if err != nil {
		t.Fatalf("gateway Health RPC: %v", err)
	}
	if healthResp.GetStatus() != "healthy" || !healthResp.GetFederationHealthy() || healthResp.GetFederationTotalProviders() < 50 {
		t.Fatalf("unexpected gateway health: %+v", healthResp)
	}

	if _, err := client.ListProviders(unauthCtx, &versusv1.ListProvidersRequest{}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated for unauthenticated ListProviders, got %v", err)
	}
	if _, err := client.WebSearch(unauthCtx, &versusv1.WebSearchRequest{Query: "test"}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated for unauthenticated WebSearch, got %v", err)
	}
	if _, err := client.GetCurrentUser(unauthCtx, &versusv1.GetCurrentUserRequest{}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated for GetCurrentUser, got %v", err)
	}

	// Wrong-key JWT rejected with Unauthenticated
	wrongSigner, _ := auth.NewJWTManager("")
	forgedTok, _, _ := wrongSigner.IssueAccessToken(&versusv1.UserProfile{Id: "forged-id", Email: "evil@x.com", Role: "admin"}, 5*time.Minute)
	forgedCtx := metadata.NewOutgoingContext(unauthCtx, metadata.Pairs("authorization", "Bearer "+forgedTok))
	if _, err := client.ListProviders(forgedCtx, &versusv1.ListProvidersRequest{}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated for forged JWT on gRPC, got %v", err)
	}

	// Unauthenticated HTTP & WS routes return 401 Unauthorized
	for _, tc := range []struct {
		method string
		path   string
		body   string
	}{
		{http.MethodGet, "/v1/providers", ""},
		{http.MethodGet, "/v1/models", ""},
		{http.MethodPost, "/v1/chat/completions", `{"model":"auto","messages":[{"role":"user","content":"hi"}]}`},
		{http.MethodPost, "/v1/embeddings", `{"input":["hi"]}`},
		{http.MethodGet, "/v1/search?q=test", ""},
		{http.MethodGet, "/v1/auth/me", ""},
	} {
		req, _ := http.NewRequest(tc.method, fmt.Sprintf("http://%s%s", rt.HTTPAddr(), tc.path), strings.NewReader(tc.body))
		resp, reqErr := http.DefaultClient.Do(req)
		if reqErr != nil {
			t.Fatalf("%s %s error: %v", tc.method, tc.path, reqErr)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusUnauthorized {
			t.Fatalf("expected 401 Unauthorized on %s %s without token, got %d", tc.method, tc.path, resp.StatusCode)
		}
	}
	if _, wsHTTPResp, wsErr := websocket.DefaultDialer.Dial(fmt.Sprintf("ws://%s/ws", rt.HTTPAddr()), nil); wsErr == nil || (wsHTTPResp != nil && wsHTTPResp.StatusCode != http.StatusUnauthorized) {
		t.Fatalf("expected WS 401 rejection without JWT, got err=%v resp=%+v", wsErr, wsHTTPResp)
	}

	// 2. Issue real EdDSA JWT & refresh session for Alice in PostgreSQL
	aliceCtx, alicePair := issueTestBearerContext(t, rt, "sub-alice-gw", "alice.gw@example.com")
	bobCtx, bobPair := issueTestBearerContext(t, rt, "sub-bob-gw", "bob.gw@example.com")

	// gRPC GetCurrentUser returns Alice
	meResp, err := client.GetCurrentUser(aliceCtx, &versusv1.GetCurrentUserRequest{})
	if err != nil || meResp.GetId() != alicePair.GetUser().GetId() || meResp.GetEmail() != "alice.gw@example.com" {
		t.Fatalf("GetCurrentUser failed: err=%v resp=%+v", err, meResp)
	}

	// gRPC ListProviders returns live provider registry
	provResp, err := client.ListProviders(aliceCtx, &versusv1.ListProvidersRequest{})
	if err != nil || int(provResp.GetTotal()) != len(provResp.GetProviders()) || provResp.GetTotal() < 50 {
		t.Fatalf("ListProviders RPC failed: err=%v total=%d", err, provResp.GetTotal())
	}

	// gRPC ListModels returns live models
	modelsResp, err := client.ListModels(aliceCtx, &versusv1.ListModelsRequest{})
	if err != nil || len(modelsResp.GetModels()) < 50 {
		t.Fatalf("ListModels RPC failed: err=%v count=%d", err, len(modelsResp.GetModels()))
	}

	// Authenticated empty messages validation on StreamChatCompletion
	badStream, err := client.StreamChatCompletion(aliceCtx, &versusv1.ChatCompletionRequest{Model: "auto"})
	if err == nil {
		_, err = badStream.Recv()
	}
	if status.Code(err) != codes.InvalidArgument {
		t.Fatalf("expected InvalidArgument on empty messages, got %v", err)
	}

	// Public /healthz passes without auth
	httpResp, err := http.Get(fmt.Sprintf("http://%s/healthz", rt.HTTPAddr()))
	if err != nil || httpResp.StatusCode != http.StatusOK {
		t.Fatalf("gateway GET /healthz failed: err=%v resp=%v", err, httpResp)
	}
	_ = httpResp.Body.Close()

	// Authenticated /ws handshake works with Bearer header
	wsHdr := http.Header{"Authorization": []string{"Bearer " + alicePair.GetAccessToken()}}
	wsConn, _, err := websocket.DefaultDialer.Dial(fmt.Sprintf("ws://%s/ws", rt.HTTPAddr()), wsHdr)
	if err != nil {
		t.Fatalf("authenticated dial gateway WS: %v", err)
	}
	t.Cleanup(func() { _ = wsConn.Close() })

	var welcome map[string]any
	if err := wsConn.ReadJSON(&welcome); err != nil || welcome["type"] != "connected" || welcome["user_id"] != alicePair.GetUser().GetId() {
		t.Fatalf("expected authenticated WS connected frame, got err=%v frame=%+v", err, welcome)
	}
	if err := wsConn.WriteJSON(map[string]string{"type": "health"}); err != nil {
		t.Fatalf("write WS health req: %v", err)
	}
	var wsHealth map[string]any
	if err := wsConn.ReadJSON(&wsHealth); err != nil || wsHealth["federation_healthy"] != true {
		t.Fatalf("expected federation_healthy=true on WS, got err=%v frame=%+v", err, wsHealth)
	}

	// 3. Multi-user PostgreSQL SyncMessages isolation (Alice cannot read Bob's messages, Bob cannot read Alice's)
	msgID := fmt.Sprintf("msg-alice-%d", time.Now().UnixNano())
	aliceSync, err := client.SyncMessages(aliceCtx, &versusv1.SyncMessagesRequest{
		SessionId: "alice-private",
		PushMessages: []*versusv1.SyncMessageRecord{
			{Id: msgID, SessionId: "alice-private", Role: "user", Content: "ALICE_SECRET_MESSAGE", Model: "auto", CreatedAtUnix: time.Now().Unix()},
		},
	})
	if err != nil || len(aliceSync.GetMessages()) == 0 {
		t.Fatalf("Alice SyncMessages failed: err=%v resp=%+v", err, aliceSync)
	}
	// An empty session ID is the authenticated user's chat-history listing operation.
	aliceHistory, err := client.SyncMessages(aliceCtx, &versusv1.SyncMessagesRequest{})
	if err != nil {
		t.Fatalf("Alice all-session SyncMessages failed: %v", err)
	}
	foundInHistory := false
	for _, message := range aliceHistory.GetMessages() {
		if message.GetId() == msgID && message.GetSessionId() == "alice-private" {
			foundInHistory = true
			break
		}
	}
	if !foundInHistory {
		t.Fatalf("Alice all-session history omitted message %q: %+v", msgID, aliceHistory.GetMessages())
	}
	bobSync, err := client.SyncMessages(bobCtx, &versusv1.SyncMessagesRequest{
		SessionId: "alice-private",
	})
	if err != nil {
		t.Fatalf("Bob SyncMessages failed: %v", err)
	}
	for _, m := range bobSync.GetMessages() {
		if m.GetId() == msgID || strings.Contains(m.GetContent(), "ALICE_SECRET_MESSAGE") {
			t.Fatalf("Bob leaked Alice's private synced message for user %s!", bobPair.GetUser().GetEmail())
		}
	}
}

func TestGatewayReportsDegradedWhenFederationOffline(t *testing.T) {
	closedPort := freeLocalPort(t)
	rt, err := server.Start(config.Config{
		GRPCAddr:          "127.0.0.1:0",
		HTTPAddr:          "127.0.0.1:0",
		FederationURL:     fmt.Sprintf("http://127.0.0.1:%d", closedPort),
		PostgresDSN:       getTestPostgresDSN(t),
		FederationTimeout: 2 * time.Second,
		Version:           "3.0.0-test",
	})
	if err != nil {
		t.Fatalf("start degraded gateway: %v", err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = rt.Stop(ctx)
	})

	conn, err := grpc.NewClient(rt.GRPCAddr(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial grpc: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })

	client := versusv1.NewCloudGatewayServiceClient(conn)
	resp, err := client.Health(context.Background(), &versusv1.HealthRequest{})
	if err != nil {
		t.Fatalf("Health RPC should return degraded payload, not transport error: %v", err)
	}
	if resp.GetStatus() != "degraded" || resp.GetFederationHealthy() {
		t.Fatalf("expected degraded health response, got %+v", resp)
	}

	httpResp, err := http.Get(fmt.Sprintf("http://%s/healthz", rt.HTTPAddr()))
	if err != nil {
		t.Fatalf("GET /healthz: %v", err)
	}
	defer httpResp.Body.Close()
	if httpResp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("expected HTTP 503 when federation down, got %d", httpResp.StatusCode)
	}
}

func TestGatewayStreamChatCompletionAndRAGInjection(t *testing.T) {
	var capturedSystemPrompt string
	var capturedSecret string

	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/health":
			_ = json.NewEncoder(w).Encode(map[string]any{"status": "healthy", "total_providers": 1, "active_keys": 1})
		case "/v1/chat/completions":
			capturedSecret = r.Header.Get("X-Internal-Gateway-Secret")
			var body struct {
				Messages []struct {
					Role    string `json:"role"`
					Content string `json:"content"`
				} `json:"messages"`
				Stream bool `json:"stream"`
			}
			_ = json.NewDecoder(r.Body).Decode(&body)
			if !body.Stream {
				t.Errorf("expected Gateway to request upstream SSE streaming")
			}
			for _, m := range body.Messages {
				if m.Role == "system" {
					capturedSystemPrompt = m.Content
				}
			}
			w.Header().Set("Content-Type", "text/event-stream")
			parts := []string{"Versus gRPC stream chunk ", "проверка UTF-8. ", strings.Repeat("токен ", 15)}
			for _, part := range parts {
				frame, _ := json.Marshal(map[string]any{
					"id": "chatcmpl-test-1",
					"model": "qwen-coder",
					"choices": []map[string]any{{
						"index": 0,
						"delta": map[string]any{"content": part},
						"finish_reason": nil,
					}},
				})
				_, _ = fmt.Fprintf(w, "data: %s\n\n", frame)
				if flusher, ok := w.(http.Flusher); ok {
					flusher.Flush()
				}
			}
			finalFrame, _ := json.Marshal(map[string]any{
				"id": "chatcmpl-test-1",
				"model": "qwen-coder",
				"choices": []map[string]any{{"index": 0, "delta": map[string]any{}, "finish_reason": "stop"}},
				"usage": map[string]any{"prompt_tokens": 42, "completion_tokens": 99},
				"_versus_meta": map[string]any{"provider": "openrouter"},
			})
			_, _ = fmt.Fprintf(w, "data: %s\n\n", finalFrame)
			_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
		default:
			http.NotFound(w, r)
		}
	}))
	defer upstream.Close()

	rt, err := server.Start(config.Config{
		GRPCAddr:          "127.0.0.1:0",
		HTTPAddr:          "127.0.0.1:0",
		FederationURL:     upstream.URL,
		PostgresDSN:       getTestPostgresDSN(t),
		InternalSecret:    "internal-hmac-test-secret",
		FederationTimeout: 5 * time.Second,
		Version:           "3.0.0-test",
	})
	if err != nil {
		t.Fatalf("start gateway: %v", err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = rt.Stop(ctx)
	})

	conn, err := grpc.NewClient(rt.GRPCAddr(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial grpc: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	client := versusv1.NewCloudGatewayServiceClient(conn)

	// Without JWT -> Unauthenticated
	unauthStream, err := client.StreamChatCompletion(context.Background(), &versusv1.ChatCompletionRequest{
		Model:    "auto",
		Messages: []*versusv1.ChatMessage{{Role: "user", Content: "hi"}},
	})
	if err == nil {
		_, err = unauthStream.Recv()
	}
	if status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated on unauthenticated StreamChatCompletion, got %v", err)
	}

	authCtx, _ := issueTestBearerContext(t, rt, "sub-stream-user", "stream@example.com")
	stream, err := client.StreamChatCompletion(authCtx, &versusv1.ChatCompletionRequest{
		Model: "auto",
		Messages: []*versusv1.ChatMessage{
			{Role: "user", Content: "Explain architecture"},
		},
		RagContext: []*versusv1.RagChunk{
			{FilePath: "proto/versus/v1/agent.proto", StartLine: 1, EndLine: 20, Score: 0.94, Content: "service LocalAgentService {}"},
		},
	})
	if err != nil {
		t.Fatalf("StreamChatCompletion: %v", err)
	}

	var assembled strings.Builder
	var chunkCount int
	var lastChunk *versusv1.ChatCompletionChunk
	for {
		ch, err := stream.Recv()
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatalf("stream recv: %v", err)
		}
		chunkCount++
		assembled.WriteString(ch.GetDeltaContent())
		lastChunk = ch
	}

	if chunkCount < 2 {
		t.Fatalf("expected multi-chunk gRPC streaming, got %d chunk(s)", chunkCount)
	}
	wantText := "Versus gRPC stream chunk проверка UTF-8. " + strings.Repeat("токен ", 15)
	if assembled.String() != wantText {
		t.Fatalf("unexpected streamed content: got %q want %q", assembled.String(), wantText)
	}
	if lastChunk == nil || !lastChunk.GetDone() || lastChunk.GetProviderSlug() != "openrouter" || lastChunk.GetCompletionTokens() != 99 {
		t.Fatalf("unexpected final chunk metadata: %+v", lastChunk)
	}
	if !strings.Contains(capturedSystemPrompt, "proto/versus/v1/agent.proto") {
		t.Fatalf("expected RAG chunk injected into system prompt, got: %q", capturedSystemPrompt)
	}
	if capturedSecret != "internal-hmac-test-secret" {
		t.Fatalf("expected internal secret forwarded, got: %q", capturedSecret)
	}
}

func TestGatewayWebSearchGRPCAndHTTP(t *testing.T) {
	searxSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"results": []map[string]any{
				{
					"title":   "Gateway Search Hit",
					"url":     "https://versus.ai/docs/search",
					"content": "Cascading SearXNG result",
					"engine":  "duckduckgo",
				},
			},
		})
	}))
	defer searxSrv.Close()

	rt, err := server.Start(config.Config{
		GRPCAddr:          "127.0.0.1:0",
		HTTPAddr:          "127.0.0.1:0",
		FederationURL:     "http://127.0.0.1:8000",
		SearXNGURL:        searxSrv.URL,
		PostgresDSN:       getTestPostgresDSN(t),
		FederationTimeout: 5 * time.Second,
		Version:           "3.0.0-test",
	})
	if err != nil {
		t.Fatalf("start gateway: %v", err)
	}
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = rt.Stop(ctx)
	})

	conn, err := grpc.NewClient(rt.GRPCAddr(), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatalf("dial grpc: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	client := versusv1.NewCloudGatewayServiceClient(conn)

	// Unauthenticated /v1/search must return 401
	unauthResp, err := http.Get(fmt.Sprintf("http://%s/v1/search?q=versus+ai", rt.HTTPAddr()))
	if err != nil {
		t.Fatal(err)
	}
	_ = unauthResp.Body.Close()
	if unauthResp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 on unauthenticated GET /v1/search, got %d", unauthResp.StatusCode)
	}

	authCtx, pair := issueTestBearerContext(t, rt, "sub-search-user", "search@example.com")

	if _, err := client.WebSearch(authCtx, &versusv1.WebSearchRequest{Query: "   "}); status.Code(err) != codes.InvalidArgument {
		t.Fatalf("expected InvalidArgument on empty search query, got %v", err)
	}

	wsResp, err := client.WebSearch(authCtx, &versusv1.WebSearchRequest{Query: "versus ai", MaxResults: 3})
	if err != nil {
		t.Fatalf("gRPC WebSearch failed: %v", err)
	}
	if wsResp.GetProviderUsed() != "searxng" || len(wsResp.GetResults()) != 1 {
		t.Fatalf("unexpected gRPC WebSearch response: %+v", wsResp)
	}

	httpReq, _ := http.NewRequest(http.MethodGet, fmt.Sprintf("http://%s/v1/search?q=versus+ai&max_results=2", rt.HTTPAddr()), nil)
	httpReq.Header.Set("Authorization", "Bearer "+pair.GetAccessToken())
	httpResp, err := http.DefaultClient.Do(httpReq)
	if err != nil {
		t.Fatalf("GET /v1/search: %v", err)
	}
	defer httpResp.Body.Close()
	if httpResp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 OK from /v1/search, got %d", httpResp.StatusCode)
	}
	var decoded struct {
		ProviderUsed string `json:"provider_used"`
		Results      []struct {
			Title string `json:"title"`
			URL   string `json:"url"`
		} `json:"results"`
	}
	if err := json.NewDecoder(httpResp.Body).Decode(&decoded); err != nil {
		t.Fatalf("decode /v1/search: %v", err)
	}
	if decoded.ProviderUsed != "searxng" || len(decoded.Results) != 1 || decoded.Results[0].URL != "https://versus.ai/docs/search" {
		t.Fatalf("unexpected HTTP /v1/search payload: %+v", decoded)
	}
}
