package server

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/browser"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/permissions"
	"github.com/versus-ai/versus/services/local-agent/internal/rag"
	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
	"github.com/versus-ai/versus/services/local-agent/internal/specs"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

// AgentGRPCServer implements LocalAgentService RPCs.
// Future-phase RPCs cleanly inherit gRPC Unimplemented status via embedded UnimplementedLocalAgentServiceServer.
type AgentGRPCServer struct {
	versusv1.UnimplementedLocalAgentServiceServer

	version    string
	startedAt  time.Time
	store      *storage.Store
	vault      *secrets.Vault
	hub        *events.Hub
	permEngine *permissions.Engine
	executor   *permissions.Executor
	ragMgr     *rag.Manager
	browserMgr *browser.Manager
}

func NewAgentGRPCServer(version string, store *storage.Store, vault *secrets.Vault, hub *events.Hub, blockedPorts ...int) *AgentGRPCServer {
	eng := permissions.NewEngine(permissions.DefaultPromptTimeout)
	embedder := rag.NewLiveSemanticEmbedder(vault)
	bMgr := browser.NewManager(blockedPorts...)
	exec := permissions.NewExecutor(store, hub, eng)
	exec.SetBrowserManager(bMgr)
	return &AgentGRPCServer{
		version:    version,
		startedAt:  time.Now(),
		store:      store,
		vault:      vault,
		hub:        hub,
		permEngine: eng,
		executor:   exec,
		ragMgr:     rag.NewManager(store, hub, embedder),
		browserMgr: bMgr,
	}
}

func (s *AgentGRPCServer) StartWatchers(ctx context.Context) {
	if s.ragMgr != nil {
		s.ragMgr.StartWatchersForExistingWorkspaces(ctx)
	}
}

func (s *AgentGRPCServer) Close() {
	if s.browserMgr != nil {
		s.browserMgr.Close()
	}
	if s.ragMgr != nil {
		s.ragMgr.Close()
	}
}

func (s *AgentGRPCServer) Health(ctx context.Context, _ *versusv1.HealthRequest) (*versusv1.HealthResponse, error) {
	journalMode, err := s.store.JournalMode(ctx)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "sqlite health check failed: %v", err)
	}
	return &versusv1.HealthResponse{
		Service:       "versus-local-agent",
		Version:       s.version,
		Status:        "healthy",
		UptimeSeconds: int64(time.Since(s.startedAt).Seconds()),
		Metadata: map[string]string{
			"sqlite_journal_mode": journalMode,
			"secrets_backend":     s.vault.Backend(),
			"active_subscribers":  strconv.Itoa(s.hub.SubscriberCount()),
		},
	}, nil
}

func (s *AgentGRPCServer) GetSystemSpecs(_ context.Context, _ *versusv1.GetSystemSpecsRequest) (*versusv1.SystemSpecsResponse, error) {
	return specs.Collect(s.version), nil
}

func (s *AgentGRPCServer) RegisterWorkspace(ctx context.Context, req *versusv1.RegisterWorkspaceRequest) (*versusv1.Workspace, error) {
	rawPath := strings.TrimSpace(req.GetRootPath())
	if rawPath == "" {
		return nil, status.Error(codes.InvalidArgument, "root_path is required")
	}

	absPath, err := filepath.Abs(rawPath)
	if err != nil {
		return nil, status.Errorf(codes.InvalidArgument, "invalid root_path: %v", err)
	}
	canonicalPath, err := filepath.EvalSymlinks(absPath)
	if err != nil {
		return nil, status.Errorf(codes.InvalidArgument, "root_path does not exist or cannot be resolved: %v", err)
	}
	info, err := os.Stat(canonicalPath)
	if err != nil || !info.IsDir() {
		return nil, status.Error(codes.InvalidArgument, "root_path must be an existing directory")
	}

	name := strings.TrimSpace(req.GetName())
	if name == "" {
		name = filepath.Base(canonicalPath)
	}

	ws, err := s.store.RegisterWorkspace(ctx, name, canonicalPath, req.GetRagEnabled())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "register workspace: %v", err)
	}
	if s.ragMgr != nil {
		if ws.RagEnabled {
			s.ragMgr.StartWatcher(ws.Id, ws.RootPath)
		} else {
			s.ragMgr.StopWatcher(ws.Id)
		}
	}
	s.hub.Publish("workspace.registered", "", map[string]any{
		"workspace_id": ws.Id,
		"name":         ws.Name,
		"root_path":    ws.RootPath,
		"rag_enabled":  ws.RagEnabled,
	})
	return ws, nil
}

func (s *AgentGRPCServer) ListWorkspaces(ctx context.Context, _ *versusv1.ListWorkspacesRequest) (*versusv1.ListWorkspacesResponse, error) {
	list, err := s.store.ListWorkspaces(ctx)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "list workspaces: %v", err)
	}
	return &versusv1.ListWorkspacesResponse{Workspaces: list}, nil
}

func (s *AgentGRPCServer) RemoveWorkspace(ctx context.Context, req *versusv1.RemoveWorkspaceRequest) (*versusv1.RemoveWorkspaceResponse, error) {
	id := strings.TrimSpace(req.GetId())
	if id == "" {
		return nil, status.Error(codes.InvalidArgument, "workspace id is required")
	}
	removed, err := s.store.RemoveWorkspace(ctx, id)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "remove workspace: %v", err)
	}
	if removed {
		if s.ragMgr != nil {
			s.ragMgr.StopWatcher(id)
		}
		s.hub.Publish("workspace.removed", "", map[string]any{"workspace_id": id})
	}
	return &versusv1.RemoveWorkspaceResponse{Removed: removed}, nil
}

func (s *AgentGRPCServer) StoreSecret(ctx context.Context, req *versusv1.StoreSecretRequest) (*versusv1.StoreSecretResponse, error) {
	if strings.TrimSpace(req.GetKey()) == "" {
		return nil, status.Error(codes.InvalidArgument, "secret key is required")
	}
	backend, err := s.vault.Store(ctx, req.GetNamespace(), req.GetKey(), req.GetValue())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "store secret: %v", err)
	}
	return &versusv1.StoreSecretResponse{Stored: true, Backend: backend}, nil
}

func (s *AgentGRPCServer) GetSecret(ctx context.Context, req *versusv1.GetSecretRequest) (*versusv1.GetSecretResponse, error) {
	if strings.TrimSpace(req.GetKey()) == "" {
		return nil, status.Error(codes.InvalidArgument, "secret key is required")
	}
	val, backend, found, err := s.vault.Get(ctx, req.GetNamespace(), req.GetKey())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "get secret: %v", err)
	}
	return &versusv1.GetSecretResponse{
		Found:   found,
		Value:   val,
		Backend: backend,
	}, nil
}

func (s *AgentGRPCServer) DeleteSecret(ctx context.Context, req *versusv1.DeleteSecretRequest) (*versusv1.DeleteSecretResponse, error) {
	if strings.TrimSpace(req.GetKey()) == "" {
		return nil, status.Error(codes.InvalidArgument, "secret key is required")
	}
	deleted, err := s.vault.Delete(ctx, req.GetNamespace(), req.GetKey())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "delete secret: %v", err)
	}
	return &versusv1.DeleteSecretResponse{Deleted: deleted}, nil
}

func (s *AgentGRPCServer) RecordAuditEvent(ctx context.Context, req *versusv1.RecordAuditEventRequest) (*versusv1.AuditEvent, error) {
	if strings.TrimSpace(req.GetTarget()) == "" {
		return nil, status.Error(codes.InvalidArgument, "target is required")
	}
	outcome := strings.TrimSpace(req.GetOutcome())
	if outcome == "" {
		outcome = "recorded"
	}
	evt := &versusv1.AuditEvent{
		WorkspaceId:  strings.TrimSpace(req.GetWorkspaceId()),
		SessionId:    strings.TrimSpace(req.GetSessionId()),
		ToolKind:     req.GetToolKind(),
		Target:       strings.TrimSpace(req.GetTarget()),
		PayloadJson:  req.GetPayloadJson(),
		Decision:     req.GetDecision(),
		Outcome:      outcome,
		ErrorMessage: req.GetErrorMessage(),
		DurationMs:   req.GetDurationMs(),
	}
	saved, err := s.store.RecordAuditEvent(ctx, evt)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "record audit event: %v", err)
	}
	s.hub.Publish("audit.event", saved.SessionId, map[string]any{
		"audit_id":     saved.Id,
		"workspace_id": saved.WorkspaceId,
		"tool_kind":    saved.ToolKind.String(),
		"target":       saved.Target,
		"decision":     saved.Decision.String(),
		"outcome":      saved.Outcome,
	})
	return saved, nil
}

func (s *AgentGRPCServer) ListAuditEvents(ctx context.Context, req *versusv1.ListAuditEventsRequest) (*versusv1.ListAuditEventsResponse, error) {
	eventsList, err := s.store.ListAuditEvents(
		ctx,
		strings.TrimSpace(req.GetWorkspaceId()),
		strings.TrimSpace(req.GetSessionId()),
		req.GetLimit(),
		req.GetOffset(),
	)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "list audit events: %v", err)
	}
	return &versusv1.ListAuditEventsResponse{Events: eventsList}, nil
}

func (s *AgentGRPCServer) WatchEvents(req *versusv1.WatchEventsRequest, stream versusv1.LocalAgentService_WatchEventsServer) error {
	ch, cancel := s.hub.Subscribe(strings.TrimSpace(req.GetSessionId()))
	defer cancel()

	// Send immediate stream-ready confirmation event so callers observe live subscription deterministically.
	readyEvt := &versusv1.AgentEvent{
		EventId:       fmt.Sprintf("ready-%d", time.Now().UnixNano()),
		Topic:         "stream.ready",
		SessionId:     strings.TrimSpace(req.GetSessionId()),
		TimestampUnix: time.Now().Unix(),
		PayloadJson:   `{"status":"connected"}`,
	}
	if err := stream.Send(readyEvt); err != nil {
		return err
	}

	for {
		select {
		case <-stream.Context().Done():
			return stream.Context().Err()
		case evt, ok := <-ch:
			if !ok {
				return nil
			}
			if err := stream.Send(evt); err != nil {
				return err
			}
		}
	}
}

func (s *AgentGRPCServer) ExecuteTool(req *versusv1.ExecuteToolRequest, stream versusv1.LocalAgentService_ExecuteToolServer) error {
	return s.executor.ExecuteTool(stream.Context(), req, stream.Send)
}

func (s *AgentGRPCServer) SubmitPermissionDecision(_ context.Context, req *versusv1.SubmitPermissionDecisionRequest) (*versusv1.SubmitPermissionDecisionResponse, error) {
	reqID := strings.TrimSpace(req.GetPermissionRequestId())
	if reqID == "" {
		return nil, status.Error(codes.InvalidArgument, "permission_request_id is required")
	}
	accepted := s.permEngine.SubmitDecision(reqID, req.GetDecision(), req.GetReason())
	return &versusv1.SubmitPermissionDecisionResponse{Accepted: accepted}, nil
}

func (s *AgentGRPCServer) IndexWorkspace(req *versusv1.IndexWorkspaceRequest, stream versusv1.LocalAgentService_IndexWorkspaceServer) error {
	wsID := strings.TrimSpace(req.GetWorkspaceId())
	if wsID == "" {
		return status.Error(codes.InvalidArgument, "workspace_id is required")
	}
	var sendErr error
	_, err := s.ragMgr.IndexWorkspace(stream.Context(), wsID, req.GetForceRebuild(), func(ev *versusv1.RagIndexProgress) {
		if sendErr != nil {
			return
		}
		if err := stream.Send(ev); err != nil {
			sendErr = err
		}
	})
	if err != nil {
		if errors.Is(err, storage.ErrNotFound) {
			return status.Errorf(codes.NotFound, "workspace %q not found", wsID)
		}
		return status.Errorf(codes.Internal, "index workspace: %v", err)
	}
	if sendErr != nil {
		return sendErr
	}
	return nil
}

func (s *AgentGRPCServer) GetRagStatus(ctx context.Context, req *versusv1.GetRagStatusRequest) (*versusv1.RagStatusResponse, error) {
	wsID := strings.TrimSpace(req.GetWorkspaceId())
	if wsID == "" {
		return nil, status.Error(codes.InvalidArgument, "workspace_id is required")
	}
	st, err := s.ragMgr.GetStatus(ctx, wsID)
	if err != nil {
		if errors.Is(err, storage.ErrNotFound) {
			return nil, status.Errorf(codes.NotFound, "workspace %q not found", wsID)
		}
		return nil, status.Errorf(codes.Internal, "get rag status: %v", err)
	}
	return st, nil
}

func (s *AgentGRPCServer) QueryRag(ctx context.Context, req *versusv1.QueryRagRequest) (*versusv1.QueryRagResponse, error) {
	wsID := strings.TrimSpace(req.GetWorkspaceId())
	if wsID == "" {
		return nil, status.Error(codes.InvalidArgument, "workspace_id is required")
	}
	q := strings.TrimSpace(req.GetQuery())
	if q == "" {
		return nil, status.Error(codes.InvalidArgument, "query is required")
	}
	if _, err := s.store.GetWorkspace(ctx, wsID); err != nil {
		if errors.Is(err, storage.ErrNotFound) {
			return nil, status.Errorf(codes.NotFound, "workspace %q not found", wsID)
		}
		return nil, status.Errorf(codes.Internal, "lookup workspace: %v", err)
	}
	resp, err := s.ragMgr.Query(ctx, wsID, q, req.GetTopK())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "query rag: %v", err)
	}
	return resp, nil
}

func (s *AgentGRPCServer) RunBrowserAction(ctx context.Context, req *versusv1.BrowserActionRequest) (*versusv1.BrowserActionResponse, error) {
	started := time.Now()
	sessionID := strings.TrimSpace(req.GetSessionId())
	if sessionID == "" {
		sessionID = "default"
	}
	wsID := strings.TrimSpace(req.GetWorkspaceId())
	rawURL := strings.TrimSpace(req.GetUrl())
	action := strings.ToLower(strings.TrimSpace(req.GetAction()))
	if action == "" {
		action = "navigate"
	}

	toolKind := versusv1.ToolKind_TOOL_KIND_BROWSER_ACTION
	if action == "navigate" || action == "extract" || action == "scrape" {
		toolKind = versusv1.ToolKind_TOOL_KIND_BROWSER_NAVIGATE
	}

	recordBrowserAudit := func(decision versusv1.PermissionDecisionKind, outcome, errMsg string) {
		payloadJSON, _ := json.Marshal(map[string]any{
			"action":   action,
			"selector": req.GetSelector(),
		})
		auditCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		saved, err := s.store.RecordAuditEvent(auditCtx, &versusv1.AuditEvent{
			WorkspaceId:  wsID,
			SessionId:    sessionID,
			ToolKind:     toolKind,
			Target:       rawURL,
			PayloadJson:  string(payloadJSON),
			Decision:     decision,
			Outcome:      outcome,
			ErrorMessage: errMsg,
			DurationMs:   time.Since(started).Milliseconds(),
		})
		if err == nil && s.hub != nil {
			s.hub.Publish("audit.event", saved.SessionId, map[string]any{
				"audit_id":     saved.Id,
				"workspace_id": saved.WorkspaceId,
				"tool_kind":    saved.ToolKind.String(),
				"target":       saved.Target,
				"decision":     saved.Decision.String(),
				"outcome":      saved.Outcome,
			})
		}
	}

	if _, valErr := s.browserMgr.ValidateURL(rawURL); valErr != nil {
		recordBrowserAudit(versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", valErr.Error())
		return nil, status.Errorf(codes.PermissionDenied, "browser SSRF policy denied url: %v", valErr)
	}

	decision, reason, appErr := s.permEngine.RequestApproval(ctx, s.hub, permissions.ApprovalRequest{
		SessionID:      sessionID,
		WorkspaceID:    wsID,
		ToolKind:       toolKind,
		Target:         rawURL,
		PayloadPreview: fmt.Sprintf("browser %s %s", action, rawURL),
	}, nil)
	if appErr != nil || decision == versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY {
		errMsg := reason
		if appErr != nil && errMsg == "" {
			errMsg = appErr.Error()
		}
		if errMsg == "" {
			errMsg = "denied by user"
		}
		recordBrowserAudit(versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED", errMsg)
		return nil, status.Errorf(codes.PermissionDenied, "browser action denied: %s", errMsg)
	}

	resp, runErr := s.browserMgr.RunAction(ctx, req)
	if runErr != nil {
		recordBrowserAudit(decision, "FAILED", runErr.Error())
		return nil, status.Errorf(codes.Internal, "browser action failed: %v", runErr)
	}

	recordBrowserAudit(decision, "COMPLETED", "")
	return resp, nil
}
