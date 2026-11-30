package server_test

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	"github.com/gorilla/websocket"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/config"
	"github.com/versus-ai/versus/services/local-agent/internal/server"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
	_ "modernc.org/sqlite"
)

func TestConfigRejectsNonLoopbackAndWeakToken(t *testing.T) {
	baseDir := t.TempDir()
	cases := []struct {
		name string
		cfg  config.Config
	}{
		{
			name: "public_grpc_bind",
			cfg:  config.Config{GRPCAddr: "0.0.0.0:50051", WSAddr: "127.0.0.1:50052", DataDir: baseDir, Token: "0123456789abcdef0123456789abcdef"},
		},
		{
			name: "public_ws_bind",
			cfg:  config.Config{GRPCAddr: "127.0.0.1:50051", WSAddr: "0.0.0.0:50052", DataDir: baseDir, Token: "0123456789abcdef0123456789abcdef"},
		},
		{
			name: "short_token",
			cfg:  config.Config{GRPCAddr: "127.0.0.1:50051", WSAddr: "127.0.0.1:50052", DataDir: baseDir, Token: "short"},
		},
		{
			name: "empty_data_dir",
			cfg:  config.Config{GRPCAddr: "127.0.0.1:50051", WSAddr: "127.0.0.1:50052", DataDir: "", Token: "0123456789abcdef0123456789abcdef"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := tc.cfg.Validate(); err == nil {
				t.Fatalf("expected validation error for %s, got nil", tc.name)
			}
		})
	}
}

func TestLocalAgentEndToEndGRPCWebSocketDPAPIAndSQLiteWAL(t *testing.T) {
	dataDir := t.TempDir()
	workspaceDir := t.TempDir()
	token, err := config.GenerateSessionToken()
	if err != nil {
		t.Fatalf("generate token: %v", err)
	}

	rt, err := server.Start(config.Config{
		GRPCAddr: "127.0.0.1:0",
		WSAddr:   "127.0.0.1:0",
		DataDir:  dataDir,
		Token:    token,
		Version:  "3.0.0-test",
	})
	if err != nil {
		t.Fatalf("start runtime: %v", err)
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
	client := versusv1.NewLocalAgentServiceClient(conn)

	// 1. Unauthenticated call to protected RPC must fail with Unauthenticated.
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := client.GetSystemSpecs(ctx, &versusv1.GetSystemSpecsRequest{}); status.Code(err) != codes.Unauthenticated {
		t.Fatalf("expected Unauthenticated without token, got %v", err)
	}

	authCtx := metadata.NewOutgoingContext(ctx, metadata.Pairs("authorization", "Bearer "+token))

	// 2. Public Health check + SQLite WAL + platform secrets backend verification.
	healthResp, err := client.Health(ctx, &versusv1.HealthRequest{})
	if err != nil {
		t.Fatalf("Health RPC: %v", err)
	}
	if healthResp.GetStatus() != "healthy" {
		t.Fatalf("unexpected health status: %s", healthResp.GetStatus())
	}
	if healthResp.GetMetadata()["sqlite_journal_mode"] != "wal" {
		t.Fatalf("expected wal mode, got %q", healthResp.GetMetadata()["sqlite_journal_mode"])
	}
	expectedBackend := "aes256gcm-keyfile"
	if runtime.GOOS == "windows" {
		expectedBackend = "windows-dpapi"
	}
	if healthResp.GetMetadata()["secrets_backend"] != expectedBackend {
		t.Fatalf("expected secrets backend %q, got %q", expectedBackend, healthResp.GetMetadata()["secrets_backend"])
	}

	// 3. System specs return real host telemetry.
	specsResp, err := client.GetSystemSpecs(authCtx, &versusv1.GetSystemSpecsRequest{})
	if err != nil {
		t.Fatalf("GetSystemSpecs: %v", err)
	}
	if specsResp.GetCpuCores() <= 0 || specsResp.GetRamTotalBytes() == 0 {
		t.Fatalf("unexpected system specs: %+v", specsResp)
	}

	// 4. WebSocket security checks: reject missing token, wrong token, and foreign origin.
	wsBase := fmt.Sprintf("ws://%s/ws", rt.WSAddr())
	if _, resp, err := websocket.DefaultDialer.Dial(wsBase, nil); err == nil || (resp != nil && resp.StatusCode != http.StatusUnauthorized) {
		t.Fatalf("expected 401 without WS token, got err=%v resp=%v", err, resp)
	}
	badOriginHeaders := http.Header{
		"Authorization": []string{"Bearer " + token},
		"Origin":        []string{"https://evil.example.com"},
	}
	if _, resp, err := websocket.DefaultDialer.Dial(wsBase, badOriginHeaders); err == nil || (resp != nil && resp.StatusCode != http.StatusForbidden) {
		t.Fatalf("expected 403 for foreign origin, got err=%v resp=%v", err, resp)
	}

	// 5. Connect authenticated WebSocket AND gRPC WatchEvents stream simultaneously.
	wsHeaders := http.Header{"Authorization": []string{"Bearer " + token}}
	wsConn, _, err := websocket.DefaultDialer.Dial(wsBase, wsHeaders)
	if err != nil {
		t.Fatalf("dial authenticated WS: %v", err)
	}
	t.Cleanup(func() { _ = wsConn.Close() })

	var connectedFrame map[string]any
	if err := wsConn.ReadJSON(&connectedFrame); err != nil {
		t.Fatalf("read WS connected frame: %v", err)
	}
	if connectedFrame["type"] != "connected" {
		t.Fatalf("expected connected frame, got %+v", connectedFrame)
	}

	// WS ping -> pong roundtrip
	if err := wsConn.WriteJSON(map[string]any{"type": "ping"}); err != nil {
		t.Fatalf("write WS ping: %v", err)
	}
	var pongFrame map[string]any
	if err := wsConn.ReadJSON(&pongFrame); err != nil {
		t.Fatalf("read WS pong: %v", err)
	}
	if pongFrame["type"] != "pong" {
		t.Fatalf("expected pong frame, got %+v", pongFrame)
	}

	// gRPC WatchEvents stream
	watchCtx, watchCancel := context.WithCancel(metadata.NewOutgoingContext(context.Background(), metadata.Pairs("authorization", "Bearer "+token)))
	defer watchCancel()
	watchStream, err := client.WatchEvents(watchCtx, &versusv1.WatchEventsRequest{})
	if err != nil {
		t.Fatalf("WatchEvents: %v", err)
	}
	readyEvt, err := watchStream.Recv()
	if err != nil {
		t.Fatalf("WatchEvents recv ready: %v", err)
	}
	if readyEvt.GetTopic() != "stream.ready" {
		t.Fatalf("expected stream.ready, got %q", readyEvt.GetTopic())
	}

	// 6. Workspace CRUD + edge cases + live event fan-out to BOTH gRPC stream & WebSocket.
	if _, err := client.RegisterWorkspace(authCtx, &versusv1.RegisterWorkspaceRequest{RootPath: filepath.Join(workspaceDir, "does-not-exist")}); status.Code(err) != codes.InvalidArgument {
		t.Fatalf("expected InvalidArgument for missing dir, got %v", err)
	}
	fileNotDir := filepath.Join(workspaceDir, "plain.txt")
	if err := os.WriteFile(fileNotDir, []byte("hello"), 0o600); err != nil {
		t.Fatalf("write temp file: %v", err)
	}
	if _, err := client.RegisterWorkspace(authCtx, &versusv1.RegisterWorkspaceRequest{RootPath: fileNotDir}); status.Code(err) != codes.InvalidArgument {
		t.Fatalf("expected InvalidArgument for file path, got %v", err)
	}

	wsObj, err := client.RegisterWorkspace(authCtx, &versusv1.RegisterWorkspaceRequest{
		Name:       "phase1-repo",
		RootPath:   workspaceDir,
		RagEnabled: true,
	})
	if err != nil {
		t.Fatalf("RegisterWorkspace: %v", err)
	}
	if wsObj.GetId() == "" || !wsObj.GetRagEnabled() {
		t.Fatalf("unexpected workspace: %+v", wsObj)
	}

	// Verify BOTH gRPC WatchEvents AND WebSocket received workspace.registered!
	grpcEvt, err := watchStream.Recv()
	if err != nil {
		t.Fatalf("WatchEvents recv workspace.registered: %v", err)
	}
	if grpcEvt.GetTopic() != "workspace.registered" {
		t.Fatalf("expected workspace.registered on gRPC stream, got %q", grpcEvt.GetTopic())
	}

	var wsEvt map[string]any
	_ = wsConn.SetReadDeadline(time.Now().Add(3 * time.Second))
	if err := wsConn.ReadJSON(&wsEvt); err != nil {
		t.Fatalf("read WS workspace.registered: %v", err)
	}
	if wsEvt["topic"] != "workspace.registered" {
		t.Fatalf("expected workspace.registered on WS, got %+v", wsEvt)
	}

	listResp, err := client.ListWorkspaces(authCtx, &versusv1.ListWorkspacesRequest{})
	if err != nil || len(listResp.GetWorkspaces()) != 1 {
		t.Fatalf("expected 1 workspace, got err=%v list=%+v", err, listResp)
	}

	// 7. OS Keychain / DPAPI secret roundtrip + verify ciphertext at rest does NOT contain plaintext!
	secretVal := []byte("refresh_tok_live_secret_9876543210_versus")
	storeResp, err := client.StoreSecret(authCtx, &versusv1.StoreSecretRequest{
		Namespace: "auth",
		Key:       "refresh_token",
		Value:     secretVal,
	})
	if err != nil || !storeResp.GetStored() || storeResp.GetBackend() != expectedBackend {
		t.Fatalf("StoreSecret failed: err=%v resp=%+v", err, storeResp)
	}

	// Verify raw SQLite ciphertext column does not contain plaintext.
	rawDB, err := sql.Open("sqlite", filepath.Join(dataDir, "local_agent.db"))
	if err != nil {
		t.Fatalf("open raw sqlite: %v", err)
	}
	defer rawDB.Close()
	var storedCipher []byte
	if err := rawDB.QueryRow(`SELECT ciphertext FROM encrypted_secrets WHERE namespace='auth' AND key='refresh_token'`).Scan(&storedCipher); err != nil {
		t.Fatalf("query raw ciphertext: %v", err)
	}
	if bytes.Contains(storedCipher, secretVal) {
		t.Fatalf("SECURITY FAILURE: plaintext secret found verbatim in SQLite ciphertext column")
	}

	getResp, err := client.GetSecret(authCtx, &versusv1.GetSecretRequest{Namespace: "auth", Key: "refresh_token"})
	if err != nil || !getResp.GetFound() || !bytes.Equal(getResp.GetValue(), secretVal) {
		t.Fatalf("GetSecret mismatch: err=%v resp=%+v", err, getResp)
	}

	// Missing secret returns Found=false without error.
	missResp, err := client.GetSecret(authCtx, &versusv1.GetSecretRequest{Namespace: "auth", Key: "does_not_exist"})
	if err != nil || missResp.GetFound() {
		t.Fatalf("expected not found, got err=%v resp=%+v", err, missResp)
	}

	delResp, err := client.DeleteSecret(authCtx, &versusv1.DeleteSecretRequest{Namespace: "auth", Key: "refresh_token"})
	if err != nil || !delResp.GetDeleted() {
		t.Fatalf("DeleteSecret failed: err=%v resp=%+v", err, delResp)
	}

	// 8. Audit event recording & filtering.
	auditSaved, err := client.RecordAuditEvent(authCtx, &versusv1.RecordAuditEventRequest{
		WorkspaceId: wsObj.GetId(),
		SessionId:   "sess-42",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_FS_WRITE,
		Target:      "README.md",
		PayloadJson: `{"bytes":128}`,
		Decision:    versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_ONCE,
		Outcome:     "executed",
		DurationMs:  14,
	})
	if err != nil || auditSaved.GetId() == "" {
		t.Fatalf("RecordAuditEvent failed: err=%v resp=%+v", err, auditSaved)
	}

	auditList, err := client.ListAuditEvents(authCtx, &versusv1.ListAuditEventsRequest{
		WorkspaceId: wsObj.GetId(),
		SessionId:   "sess-42",
		Limit:       10,
	})
	if err != nil || len(auditList.GetEvents()) != 1 || auditList.GetEvents()[0].GetTarget() != "README.md" {
		t.Fatalf("ListAuditEvents mismatch: err=%v list=%+v", err, auditList)
	}

	// 9. HTTP /healthz check.
	httpResp, err := http.Get(fmt.Sprintf("http://%s/healthz", rt.WSAddr()))
	if err != nil {
		t.Fatalf("GET /healthz: %v", err)
	}
	defer httpResp.Body.Close()
	if httpResp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 /healthz, got %d", httpResp.StatusCode)
	}
	var hz map[string]any
	if err := json.NewDecoder(httpResp.Body).Decode(&hz); err != nil {
		t.Fatalf("decode /healthz: %v", err)
	}
	if hz["status"] != "healthy" || hz["sqlite_journal_mode"] != "wal" {
		t.Fatalf("unexpected /healthz body: %+v", hz)
	}

	// 10. Phase 4 RAG RPCs and Phase 5 Browser RPCs + SSRF audit enforcement.
	ragResp, err := client.QueryRag(authCtx, &versusv1.QueryRagRequest{WorkspaceId: wsObj.GetId(), Query: "hello", TopK: 5})
	if err != nil {
		t.Fatalf("expected live Phase 4 QueryRag to succeed on registered workspace, got %v", err)
	}
	if len(ragResp.GetChunks()) != 0 {
		t.Fatalf("expected 0 chunks before workspace indexing, got %d", len(ragResp.GetChunks()))
	}
	_, ssrfErr := client.RunBrowserAction(authCtx, &versusv1.BrowserActionRequest{
		SessionId:   "runtime-ssrf-check",
		WorkspaceId: wsObj.GetId(),
		Action:      "navigate",
		Url:         "http://169.254.169.254/latest/meta-data/",
	})
	if status.Code(ssrfErr) != codes.PermissionDenied {
		t.Fatalf("expected PermissionDenied for metadata SSRF in RunBrowserAction, got %v", ssrfErr)
	}
	ssrfAudit, err := client.ListAuditEvents(authCtx, &versusv1.ListAuditEventsRequest{SessionId: "runtime-ssrf-check", Limit: 10})
	if err != nil || len(ssrfAudit.GetEvents()) == 0 || ssrfAudit.GetEvents()[0].GetOutcome() != "DENIED_POLICY" {
		t.Fatalf("expected DENIED_POLICY audit event for blocked SSRF, got err=%v events=%+v", err, ssrfAudit.GetEvents())
	}

	// 11. Workspace removal.
	remResp, err := client.RemoveWorkspace(authCtx, &versusv1.RemoveWorkspaceRequest{Id: wsObj.GetId()})
	if err != nil || !remResp.GetRemoved() {
		t.Fatalf("RemoveWorkspace failed: err=%v resp=%+v", err, remResp)
	}
}
