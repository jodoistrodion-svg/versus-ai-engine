package permissions

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

func createDirLink(t *testing.T, linkPath, targetPath string) {
	t.Helper()
	if err := os.Symlink(targetPath, linkPath); err == nil {
		return
	}
	if runtime.GOOS == "windows" {
		// Directory junctions (/J) work without administrator privilege on Windows.
		cmd := exec.Command("cmd", "/c", "mklink", "/J", linkPath, targetPath)
		if out, err := cmd.CombinedOutput(); err == nil {
			return
		} else {
			t.Skipf("symlink/junction creation unavailable on this host: %v (%s)", err, string(out))
		}
	}
	t.Skip("symlink creation unavailable on this host")
}

func TestPathCanonicalizationBlocksTraversalAndSymlinkEscape(t *testing.T) {
	base := t.TempDir()
	wsRoot := filepath.Join(base, "workspace")
	outsideDir := filepath.Join(base, "outside")
	if err := os.MkdirAll(filepath.Join(wsRoot, "sub"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(outsideDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(outsideDir, "secret.txt"), []byte("nope"), 0o644); err != nil {
		t.Fatal(err)
	}

	// Valid inside paths (existing & non-existent nested)
	_, resolved1, err := ResolveInsideWorkspace(wsRoot, "sub/hello.txt")
	if err != nil {
		t.Fatalf("expected valid relative path, got: %v", err)
	}
	if filepath.Base(resolved1) != "hello.txt" {
		t.Fatalf("unexpected resolved path: %s", resolved1)
	}

	_, resolved2, err := ResolveInsideWorkspace(wsRoot, "newdir/nested/file.txt")
	if err != nil {
		t.Fatalf("expected valid missing-dir path, got: %v", err)
	}
	if filepath.Base(resolved2) != "file.txt" {
		t.Fatalf("unexpected resolved missing path: %s", resolved2)
	}

	// Traversal attacks
	for _, bad := range []string{
		"../outside/secret.txt",
		"sub/../../outside/secret.txt",
		filepath.Join(outsideDir, "secret.txt"),
	} {
		if _, _, err := ResolveInsideWorkspace(wsRoot, bad); err == nil {
			t.Fatalf("expected traversal rejection for %q", bad)
		}
	}

	// Symlink / junction escape
	escapeLink := filepath.Join(wsRoot, "escape_link")
	createDirLink(t, escapeLink, outsideDir)
	if rRoot, rTarget, err := ResolveInsideWorkspace(wsRoot, "escape_link/secret.txt"); err == nil {
		t.Fatalf("expected symlink/junction escape rejection (root=%q target=%q)", rRoot, rTarget)
	}
}

func TestShellPolicyAllowlistAndDenylist(t *testing.T) {
	goodCases := []struct {
		cmd  string
		args []string
	}{
		{"git", []string{"status"}},
		{"go", []string{"version"}},
		{"python", []string{"--version"}},
	}
	for _, tc := range goodCases {
		if _, _, err := ValidateShellCommand(tc.cmd, tc.args); err != nil {
			t.Fatalf("expected allowed command %q %v, got %v", tc.cmd, tc.args, err)
		}
	}

	badCases := []struct {
		cmd  string
		args []string
	}{
		{"cmd", []string{"/c", "dir"}},
		{"powershell.exe", []string{"-enc", "QQ=="}},
		{"bash", []string{"-c", "ls"}},
		{"rm", []string{"-rf", "/"}},
		{"del", []string{"/s", "C:\\*"}},
		{"format", []string{"C:"}},
		{"git;rm", []string{"-rf"}},
		{"git", []string{"--exec=evil"}},
		{"git", []string{"-c", "core.fsmonitor=evil", "status"}},
		{"unknown_binary_xyz", []string{}},
	}
	for _, tc := range badCases {
		if _, _, err := ValidateShellCommand(tc.cmd, tc.args); err == nil {
			t.Fatalf("expected policy rejection for %q %v", tc.cmd, tc.args)
		}
	}
}

func TestPermissionEngineTimeoutAndCancelFailClosed(t *testing.T) {
	hub := events.NewHub()
	eng := NewEngine(60 * time.Millisecond)

	// 1. Timeout must return DENY and clean up pending map
	var capturedID string
	dec, _, err := eng.RequestApproval(context.Background(), hub, ApprovalRequest{
		SessionID:   "s1",
		WorkspaceID: "w1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_FS_WRITE,
		Target:      "test.txt",
	}, func(id string) { capturedID = id })
	if err == nil || dec != versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY {
		t.Fatalf("expected timeout DENY, got dec=%v err=%v", dec, err)
	}
	if eng.PendingCount() != 0 {
		t.Fatalf("expected 0 pending prompts after timeout, got %d", eng.PendingCount())
	}
	if eng.SubmitDecision(capturedID, versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_ONCE, "late") {
		t.Fatalf("late SubmitDecision after timeout must return false")
	}

	// 2. Cancelled context (disconnected UI/RPC) must return DENY immediately with 0 pending leaks
	engLong := NewEngine(10 * time.Second)
	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		time.Sleep(30 * time.Millisecond)
		cancel()
	}()
	dec2, _, err2 := engLong.RequestApproval(ctx, hub, ApprovalRequest{
		SessionID:   "s1",
		WorkspaceID: "w1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_SHELL_EXEC,
		Target:      "go version",
	}, nil)
	if err2 == nil || dec2 != versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY {
		t.Fatalf("expected cancel DENY, got dec=%v err=%v", dec2, err2)
	}
	if engLong.PendingCount() != 0 {
		t.Fatalf("expected 0 pending prompts after cancel, got %d", engLong.PendingCount())
	}
}

func TestExecutorEndToEndApprovalSessionGrantAndAuditLog(t *testing.T) {
	dataDir := t.TempDir()
	wsDir := t.TempDir()

	store, err := storage.Open(dataDir)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	ws, err := store.RegisterWorkspace(context.Background(), "sandbox-ws", wsDir, true)
	if err != nil {
		t.Fatal(err)
	}

	hub := events.NewHub()
	eng := NewEngine(5 * time.Second)
	ex := NewExecutor(store, hub, eng)

	runTool := func(req *versusv1.ExecuteToolRequest, autoDecision *versusv1.PermissionDecisionKind) ([]*versusv1.ToolExecutionEvent, error) {
		var evts []*versusv1.ToolExecutionEvent
		err := ex.ExecuteTool(context.Background(), req, func(e *versusv1.ToolExecutionEvent) error {
			evts = append(evts, e)
			if e.GetStatus() == "PENDING_APPROVAL" && autoDecision != nil {
				go func(pid string, d versusv1.PermissionDecisionKind) {
					eng.SubmitDecision(pid, d, "test-decision")
				}(e.GetPermissionRequestId(), *autoDecision)
			}
			return nil
		})
		return evts, err
	}

	allowOnce := versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_ONCE
	allowSess := versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_ALLOW_SESSION
	deny := versusv1.PermissionDecisionKind_PERMISSION_DECISION_KIND_DENY

	// 1. FS_WRITE approved once
	evts, err := runTool(&versusv1.ExecuteToolRequest{
		WorkspaceId: ws.Id,
		SessionId:   "sess-1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_FS_WRITE,
		Target:      "notes/hello.txt",
		FileContent: []byte("hello phase 3"),
	}, &allowOnce)
	if err != nil || evts[len(evts)-1].GetStatus() != "COMPLETED" {
		t.Fatalf("FS_WRITE failed: err=%v evts=%v", err, evts)
	}

	// 2. FS_READ auto-allowed inside workspace
	readEvts, err := runTool(&versusv1.ExecuteToolRequest{
		WorkspaceId: ws.Id,
		SessionId:   "sess-1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_FS_READ,
		Target:      "notes/hello.txt",
	}, nil)
	if err != nil || readEvts[len(readEvts)-1].GetStatus() != "COMPLETED" {
		t.Fatalf("FS_READ failed: err=%v evts=%v", err, readEvts)
	}
	if readEvts[1].GetStdoutChunk() != "hello phase 3" {
		t.Fatalf("unexpected FS_READ content: %q", readEvts[1].GetStdoutChunk())
	}

	// 3. SHELL_EXEC ("go version") with ALLOW_SESSION -> 2nd run requires zero prompt
	shEvts1, err := runTool(&versusv1.ExecuteToolRequest{
		WorkspaceId: ws.Id,
		SessionId:   "sess-1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_SHELL_EXEC,
		Command:     "go",
		Args:        []string{"version"},
	}, &allowSess)
	if err != nil || shEvts1[len(shEvts1)-1].GetStatus() != "COMPLETED" {
		t.Fatalf("SHELL_EXEC 1 failed: err=%v evts=%v", err, shEvts1)
	}

	shEvts2, err := runTool(&versusv1.ExecuteToolRequest{
		WorkspaceId: ws.Id,
		SessionId:   "sess-1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_SHELL_EXEC,
		Command:     "go",
		Args:        []string{"version"},
	}, nil)
	if err != nil || shEvts2[len(shEvts2)-1].GetStatus() != "COMPLETED" {
		t.Fatalf("SHELL_EXEC 2 (session grant) failed: err=%v evts=%v", err, shEvts2)
	}
	for _, e := range shEvts2 {
		if e.GetStatus() == "PENDING_APPROVAL" {
			t.Fatalf("2nd SHELL_EXEC should not emit PENDING_APPROVAL under ALLOW_SESSION")
		}
	}

	// 4. FS_DELETE denied -> file preserved
	delDenyEvts, err := runTool(&versusv1.ExecuteToolRequest{
		WorkspaceId: ws.Id,
		SessionId:   "sess-1",
		ToolKind:    versusv1.ToolKind_TOOL_KIND_FS_DELETE,
		Target:      "notes/hello.txt",
	}, &deny)
	if err != nil || delDenyEvts[len(delDenyEvts)-1].GetStatus() != "DENIED" {
		t.Fatalf("expected DENIED status, got err=%v evts=%v", err, delDenyEvts)
	}
	if _, statErr := os.Stat(filepath.Join(wsDir, "notes", "hello.txt")); statErr != nil {
		t.Fatalf("file should still exist after DENY: %v", statErr)
	}

	// 5. Verify SQLite WAL audit log recorded all outcomes
	audits, err := store.ListAuditEvents(context.Background(), ws.Id, "sess-1", 20, 0)
	if err != nil {
		t.Fatal(err)
	}
	if len(audits) < 5 {
		t.Fatalf("expected >= 5 persisted audit events, got %d", len(audits))
	}
}
