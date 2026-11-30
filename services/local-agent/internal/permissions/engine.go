package permissions

import (
	"context"
	"fmt"
	"sync"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
)

const DefaultPromptTimeout = 60 * time.Second

type DecisionResult struct {
	Decision versusv1.PermissionDecisionKind
	Reason   string
}

type ApprovalRequest struct {
	SessionID      string
	WorkspaceID    string
	ToolKind       versusv1.ToolKind
	Target         string
	PayloadPreview string
}

// Engine manages interactive user approvals, session-scoped grants, and strict timeouts.
// Disconnected/cancelled requests or timed-out prompts strictly fail closed (DENY) with zero leaks.
type Engine struct {
	mu            sync.Mutex
	promptTimeout time.Duration
	pending       map[string]chan DecisionResult
	sessionGrants map[string]map[string]bool
}

func NewEngine(promptTimeout time.Duration) *Engine {
	if promptTimeout <= 0 {
		promptTimeout = DefaultPromptTimeout
	}
	return &Engine{
		promptTimeout: promptTimeout,
		pending:       make(map[string]chan DecisionResult),
		sessionGrants: make(map[string]map[string]bool),
	}
}

func (e *Engine) PendingCount() int {
	e.mu.Lock()
	defer e.mu.Unlock()
	return len(e.pending)
}

func grantKey(kind versusv1.ToolKind, target string) string {
	return fmt.Sprintf("%s:%s", kind.String(), target)
}

// RequestApproval checks session grants or emits a live permission.requested event and waits
// bounded by ctx and promptTimeout. On timeout or cancellation, it removes the pending entry
// and fails closed with PERMISSION_DECISION_KIND_DENY.
func (e *Engine) RequestApproval(
	ctx context.Context,
	hub *events.Hub,
	req ApprovalRequest,
	onPromptID func(permReqID string),
) (versusv1.PermissionDecisionKind, string, error) {
	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = "default"
	}

	// Read-only inside an already-canonicalized workspace is permitted without interactive modal.
	if req.ToolKind == versusv1.ToolKind_TOOL_KIND_FS_READ {
		return versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_ONCE, "workspace read allowed", nil
	}

	gKey := grantKey(req.ToolKind, req.Target)
	e.mu.Lock()
	if grants, ok := e.sessionGrants[sessionID]; ok && grants[gKey] {
		e.mu.Unlock()
		return versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_SESSION, "session grant active", nil
	}

	permReqID := uuid.NewString()
	ch := make(chan DecisionResult, 1)
	e.pending[permReqID] = ch
	e.mu.Unlock()

	defer func() {
		e.mu.Lock()
		delete(e.pending, permReqID)
		e.mu.Unlock()
	}()

	if onPromptID != nil {
		onPromptID(permReqID)
	}

	if hub != nil {
		hub.Publish("permission.requested", sessionID, map[string]any{
			"permission_request_id": permReqID,
			"session_id":            sessionID,
			"workspace_id":          req.WorkspaceID,
			"tool_kind":             req.ToolKind.String(),
			"target":                req.Target,
			"payload_preview":       req.PayloadPreview,
		})
	}

	timer := time.NewTimer(e.promptTimeout)
	defer timer.Stop()

	select {
	case res := <-ch:
		if res.Decision == versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_SESSION {
			e.mu.Lock()
			if e.sessionGrants[sessionID] == nil {
				e.sessionGrants[sessionID] = make(map[string]bool)
			}
			e.sessionGrants[sessionID][gKey] = true
			e.mu.Unlock()
		}
		if res.Decision != versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_ONCE &&
			res.Decision != versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_SESSION {
			return versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, res.Reason, nil
		}
		return res.Decision, res.Reason, nil

	case <-timer.C:
		if hub != nil {
			hub.Publish("permission.resolved", sessionID, map[string]any{
				"permission_request_id": permReqID,
				"decision":              "DENY_TIMEOUT",
			})
		}
		return versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "permission prompt timed out", fmt.Errorf("permission prompt timed out after %s", e.promptTimeout)

	case <-ctx.Done():
		if hub != nil {
			hub.Publish("permission.resolved", sessionID, map[string]any{
				"permission_request_id": permReqID,
				"decision":              "DENY_CANCELLED",
			})
		}
		return versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "client disconnected or cancelled", ctx.Err()
	}
}

// SubmitDecision delivers a user decision to a waiting RequestApproval call.
// Returns false if the request ID is unknown, already resolved, or expired.
func (e *Engine) SubmitDecision(permReqID string, decision versusv1.PermissionDecisionKind, reason string) bool {
	e.mu.Lock()
	ch, ok := e.pending[permReqID]
	if ok {
		delete(e.pending, permReqID)
	}
	e.mu.Unlock()

	if !ok {
		return false
	}

	select {
	case ch <- DecisionResult{Decision: decision, Reason: reason}:
		return true
	default:
		return false
	}
}
