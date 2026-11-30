package permissions

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/pkg/websearch"
	"github.com/versus-ai/versus/services/local-agent/internal/browser"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const (
	maxFSReadBytes       = 2 * 1024 * 1024 // 2 MiB safety cap
	maxShellOutputBytes  = 1 * 1024 * 1024 // 1 MiB cap per stream
	defaultShellTimeout  = 30 * time.Second
	maxShellTimeout      = 120 * time.Second
)

type Executor struct {
	store      *storage.Store
	hub        *events.Hub
	engine     *Engine
	browserMgr *browser.Manager
	searcher   *websearch.Searcher
}

func NewExecutor(store *storage.Store, hub *events.Hub, engine *Engine) *Executor {
	return &Executor{
		store:      store,
		hub:        hub,
		engine:     engine,
		browserMgr: browser.NewManager(),
		searcher:   websearch.NewSearcher(os.Getenv("VERSUS_SEARXNG_URL")),
	}
}

func (ex *Executor) SetBrowserManager(mgr *browser.Manager) {
	if mgr != nil {
		ex.browserMgr = mgr
	}
}

func (ex *Executor) SetSearcher(s *websearch.Searcher) {
	if s != nil {
		ex.searcher = s
	}
}

func (ex *Executor) ExecuteTool(
	ctx context.Context,
	req *versusv1.ExecuteToolRequest,
	emit func(*versusv1.ToolExecutionEvent) error,
) error {
	start := time.Now()
	execID := uuid.NewString()
	wsID := strings.TrimSpace(req.GetWorkspaceId())
	sessionID := strings.TrimSpace(req.GetSessionId())
	if sessionID == "" {
		sessionID = "default"
	}

	isRemoteOrWeb := req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_BROWSER_NAVIGATE ||
		req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_BROWSER_ACTION ||
		req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_WEB_SEARCH

	var ws *versusv1.Workspace
	if wsID == "" {
		if !isRemoteOrWeb {
			return status.Error(codes.InvalidArgument, "workspace_id is required")
		}
	} else {
		var wsErr error
		ws, wsErr = ex.store.GetWorkspace(ctx, wsID)
		if wsErr != nil {
			if errors.Is(wsErr, storage.ErrNotFound) {
				ex.recordAudit(wsID, sessionID, req.GetToolKind(), req.GetTarget(), nil,
					versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", "workspace not found", start)
				return status.Errorf(codes.NotFound, "workspace %q not found", wsID)
			}
			return status.Errorf(codes.Internal, "lookup workspace: %v", wsErr)
		}
	}

	var (
		err             error
		canonicalRoot   string
		canonicalTarget string
		validatedCmd    string
		validatedArgs   []string
		browserReq      *versusv1.BrowserActionRequest
		searchQuery     string
		targetLabel     string
		preview         string
	)

	// 1. Strict policy & sandbox validation BEFORE prompting the user.
	switch req.GetToolKind() {
	case versusv1.ToolKind_TOOL_KIND_FS_READ,
		versusv1.ToolKind_TOOL_KIND_FS_WRITE,
		versusv1.ToolKind_TOOL_KIND_FS_DELETE:
		canonicalRoot, canonicalTarget, err = ResolveInsideWorkspace(ws.GetRootPath(), req.GetTarget())
		if err != nil {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), req.GetTarget(), nil,
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", err.Error(), start)
			return status.Errorf(codes.PermissionDenied, "sandbox policy denied path: %v", err)
		}
		if req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_FS_DELETE && canonicalTarget == canonicalRoot {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), req.GetTarget(), nil,
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", ErrDeleteRootDenied.Error(), start)
			return status.Error(codes.PermissionDenied, ErrDeleteRootDenied.Error())
		}
		targetLabel = canonicalTarget
		if req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_FS_WRITE {
			preview = fmt.Sprintf("write %d bytes", len(req.GetFileContent()))
		}

	case versusv1.ToolKind_TOOL_KIND_SHELL_EXEC:
		canonicalRoot, _, err = ResolveInsideWorkspace(ws.GetRootPath(), ".")
		if err != nil {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), req.GetCommand(), nil,
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", err.Error(), start)
			return status.Errorf(codes.PermissionDenied, "workspace root invalid: %v", err)
		}
		validatedCmd, validatedArgs, err = ValidateShellCommand(req.GetCommand(), req.GetArgs())
		if err != nil {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), req.GetCommand(), map[string]any{"args": req.GetArgs()},
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", err.Error(), start)
			return status.Errorf(codes.PermissionDenied, "shell policy denied command: %v", err)
		}
		targetLabel = strings.TrimSpace(validatedCmd + " " + strings.Join(validatedArgs, " "))
		preview = targetLabel

	case versusv1.ToolKind_TOOL_KIND_BROWSER_NAVIGATE,
		versusv1.ToolKind_TOOL_KIND_BROWSER_ACTION:
		rawURL := strings.TrimSpace(req.GetTarget())
		if _, valErr := ex.browserMgr.ValidateURL(rawURL); valErr != nil {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), rawURL, map[string]any{"action": req.GetCommand()},
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", valErr.Error(), start)
			return status.Errorf(codes.PermissionDenied, "browser SSRF policy denied url: %v", valErr)
		}
		act := strings.TrimSpace(req.GetCommand())
		if act == "" {
			if req.GetToolKind() == versusv1.ToolKind_TOOL_KIND_BROWSER_NAVIGATE {
				act = "navigate"
			} else {
				act = "screenshot"
			}
		}
		var selector, script string
		if len(req.GetArgs()) > 0 {
			selector = req.GetArgs()[0]
		}
		if len(req.GetArgs()) > 1 {
			script = req.GetArgs()[1]
		}
		if len(req.GetFileContent()) > 0 {
			var opts struct {
				Action   string `json:"action"`
				Selector string `json:"selector"`
				Script   string `json:"script"`
			}
			if json.Unmarshal(req.GetFileContent(), &opts) == nil {
				if strings.TrimSpace(opts.Action) != "" {
					act = strings.TrimSpace(opts.Action)
				}
				if strings.TrimSpace(opts.Selector) != "" {
					selector = strings.TrimSpace(opts.Selector)
				}
				if strings.TrimSpace(opts.Script) != "" {
					script = strings.TrimSpace(opts.Script)
				}
			}
		}
		browserReq = &versusv1.BrowserActionRequest{
			SessionId:      sessionID,
			WorkspaceId:    wsID,
			Action:         act,
			Url:            rawURL,
			Selector:       selector,
			Script:         script,
			TimeoutSeconds: req.GetTimeoutSeconds(),
		}
		targetLabel = rawURL
		preview = fmt.Sprintf("browser %s %s", act, rawURL)

	case versusv1.ToolKind_TOOL_KIND_WEB_SEARCH:
		searchQuery = strings.TrimSpace(req.GetTarget())
		if searchQuery == "" {
			searchQuery = strings.TrimSpace(req.GetCommand())
		}
		if searchQuery == "" {
			ex.recordAudit(wsID, sessionID, req.GetToolKind(), "", nil,
				versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED_POLICY", "search query is required", start)
			return status.Error(codes.InvalidArgument, "search query is required in target")
		}
		targetLabel = searchQuery
		preview = "web_search: " + searchQuery

	default:
		return status.Errorf(codes.InvalidArgument, "unsupported tool_kind %v", req.GetToolKind())
	}

	// 2. Request user permission (or session grant / workspace read).
	decision, reason, appErr := ex.engine.RequestApproval(ctx, ex.hub, ApprovalRequest{
		SessionID:      sessionID,
		WorkspaceID:    wsID,
		ToolKind:       req.GetToolKind(),
		Target:         targetLabel,
		PayloadPreview: preview,
	}, func(permReqID string) {
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:         execID,
			Status:              "PENDING_APPROVAL",
			PermissionRequestId: permReqID,
			TimestampUnix:       time.Now().Unix(),
		})
	})

	if appErr != nil || decision == versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY {
		errMsg := reason
		if appErr != nil && errMsg == "" {
			errMsg = appErr.Error()
		}
		if errMsg == "" {
			errMsg = "denied by user"
		}
		ex.recordAudit(wsID, sessionID, req.GetToolKind(), targetLabel, map[string]any{"args": validatedArgs},
			versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY, "DENIED", errMsg, start)
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "DENIED",
			ExitCode:      1,
			ErrorMessage:  errMsg,
			TimestampUnix: time.Now().Unix(),
		})
		return nil
	}

	_ = emit(&versusv1.ToolExecutionEvent{
		ExecutionId:   execID,
		Status:        "RUNNING",
		TimestampUnix: time.Now().Unix(),
	})

	// 3. Execute sandboxed tool & record audit outcome.
	var execErr error
	var exitCode int32

	switch req.GetToolKind() {
	case versusv1.ToolKind_TOOL_KIND_FS_READ:
		info, statErr := os.Stat(canonicalTarget)
		if statErr != nil {
			execErr = statErr
			exitCode = 1
			break
		}
		if info.IsDir() {
			execErr = errors.New("target is a directory, not a file")
			exitCode = 1
			break
		}
		if info.Size() > maxFSReadBytes {
			execErr = fmt.Errorf("file exceeds %d byte safety limit (%d bytes)", maxFSReadBytes, info.Size())
			exitCode = 1
			break
		}
		data, readErr := os.ReadFile(canonicalTarget)
		if readErr != nil {
			execErr = readErr
			exitCode = 1
			break
		}
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "RUNNING",
			StdoutChunk:   string(data),
			TimestampUnix: time.Now().Unix(),
		})

	case versusv1.ToolKind_TOOL_KIND_FS_WRITE:
		parent := filepath.Dir(canonicalTarget)
		if mkErr := os.MkdirAll(parent, 0o755); mkErr != nil {
			execErr = mkErr
			exitCode = 1
			break
		}
		// Re-verify canonicalized path after parent directories exist (blocks TOCTOU symlink swaps).
		_, reVerified, reErr := ResolveInsideWorkspace(canonicalRoot, canonicalTarget)
		if reErr != nil {
			execErr = reErr
			exitCode = 1
			break
		}
		if writeErr := os.WriteFile(reVerified, req.GetFileContent(), 0o644); writeErr != nil {
			execErr = writeErr
			exitCode = 1
			break
		}
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "RUNNING",
			StdoutChunk:   fmt.Sprintf("wrote %d bytes to %s", len(req.GetFileContent()), reVerified),
			TimestampUnix: time.Now().Unix(),
		})

	case versusv1.ToolKind_TOOL_KIND_FS_DELETE:
		if rmErr := os.Remove(canonicalTarget); rmErr != nil {
			execErr = rmErr
			exitCode = 1
			break
		}
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "RUNNING",
			StdoutChunk:   fmt.Sprintf("deleted %s", canonicalTarget),
			TimestampUnix: time.Now().Unix(),
		})

	case versusv1.ToolKind_TOOL_KIND_SHELL_EXEC:
		timeout := defaultShellTimeout
		if req.GetTimeoutSeconds() > 0 {
			timeout = time.Duration(req.GetTimeoutSeconds()) * time.Second
			if timeout > maxShellTimeout {
				timeout = maxShellTimeout
			}
		}
		cmdCtx, cancel := context.WithTimeout(ctx, timeout)
		defer cancel()

		cmd := exec.CommandContext(cmdCtx, validatedCmd, validatedArgs...)
		cmd.Dir = canonicalRoot
		var outBuf, errBuf limitedBuffer
		outBuf.limit = maxShellOutputBytes
		errBuf.limit = maxShellOutputBytes
		cmd.Stdout = &outBuf
		cmd.Stderr = &errBuf

		runErr := cmd.Run()
		if outBuf.Len() > 0 || errBuf.Len() > 0 {
			_ = emit(&versusv1.ToolExecutionEvent{
				ExecutionId:   execID,
				Status:        "RUNNING",
				StdoutChunk:   outBuf.String(),
				StderrChunk:   errBuf.String(),
				TimestampUnix: time.Now().Unix(),
			})
		}
		if runErr != nil {
			execErr = runErr
			var exitErr *exec.ExitError
			if errors.As(runErr, &exitErr) {
				exitCode = int32(exitErr.ExitCode())
			} else {
				exitCode = 1
			}
		}

	case versusv1.ToolKind_TOOL_KIND_BROWSER_NAVIGATE,
		versusv1.ToolKind_TOOL_KIND_BROWSER_ACTION:
		resp, bErr := ex.browserMgr.RunAction(ctx, browserReq)
		if bErr != nil {
			execErr = bErr
			exitCode = 1
			break
		}
		summary, _ := json.Marshal(map[string]any{
			"title":            resp.GetTitle(),
			"final_url":        resp.GetFinalUrl(),
			"text_content":     resp.GetTextContent(),
			"eval_result_json": resp.GetEvalResultJson(),
			"screenshot_bytes": len(resp.GetScreenshotPng()),
		})
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "RUNNING",
			StdoutChunk:   string(summary),
			TimestampUnix: time.Now().Unix(),
		})

	case versusv1.ToolKind_TOOL_KIND_WEB_SEARCH:
		wsResp, sErr := ex.searcher.Search(ctx, &versusv1.WebSearchRequest{
			Query:      searchQuery,
			MaxResults: 8,
		})
		if sErr != nil {
			execErr = sErr
			exitCode = 1
			break
		}
		outJSON, _ := json.Marshal(wsResp)
		_ = emit(&versusv1.ToolExecutionEvent{
			ExecutionId:   execID,
			Status:        "RUNNING",
			StdoutChunk:   string(outJSON),
			TimestampUnix: time.Now().Unix(),
		})
	}

	outcome := "COMPLETED"
	errStr := ""
	finalStatus := "COMPLETED"
	if execErr != nil {
		outcome = "FAILED"
		finalStatus = "FAILED"
		errStr = execErr.Error()
	}

	ex.recordAudit(wsID, sessionID, req.GetToolKind(), targetLabel, map[string]any{"args": validatedArgs},
		decision, outcome, errStr, start)

	if ex.hub != nil {
		ex.hub.Publish("tool.executed", sessionID, map[string]any{
			"execution_id": execID,
			"workspace_id": wsID,
			"tool_kind":    req.GetToolKind().String(),
			"target":       targetLabel,
			"outcome":      outcome,
			"exit_code":    exitCode,
		})
	}

	return emit(&versusv1.ToolExecutionEvent{
		ExecutionId:   execID,
		Status:        finalStatus,
		ExitCode:      exitCode,
		ErrorMessage:  errStr,
		TimestampUnix: time.Now().Unix(),
	})
}

func (ex *Executor) recordAudit(
	wsID, sessionID string,
	kind versusv1.ToolKind,
	target string,
	payload map[string]any,
	decision versusv1.PermissionDecisionKind,
	outcome string,
	errMsg string,
	start time.Time,
) {
	payloadStr := "{}"
	if payload != nil {
		if b, err := json.Marshal(payload); err == nil {
			payloadStr = string(b)
		}
	}
	auditCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	_, _ = ex.store.RecordAuditEvent(auditCtx, &versusv1.AuditEvent{
		WorkspaceId:  wsID,
		SessionId:    sessionID,
		ToolKind:     kind,
		Target:       target,
		PayloadJson:  payloadStr,
		Decision:     decision,
		Outcome:      outcome,
		ErrorMessage: errMsg,
		DurationMs:   time.Since(start).Milliseconds(),
	})
}

type limitedBuffer struct {
	buf   bytes.Buffer
	limit int
}

func (b *limitedBuffer) Write(p []byte) (int, error) {
	if b.buf.Len() >= b.limit {
		return len(p), nil
	}
	remain := b.limit - b.buf.Len()
	if len(p) > remain {
		_, _ = b.buf.Write(p[:remain])
		return len(p), io.ErrShortWrite
	}
	return b.buf.Write(p)
}

func (b *limitedBuffer) Len() int       { return b.buf.Len() }
func (b *limitedBuffer) String() string { return b.buf.String() }
