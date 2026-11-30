package browser

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os/exec"
	"runtime"
	"strconv"
	"strings"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

func isPIDRunning(pid int) bool {
	if pid <= 0 {
		return false
	}
	if runtime.GOOS == "windows" {
		out, err := exec.Command("tasklist", "/FI", "PID eq "+strconv.Itoa(pid), "/NH").CombinedOutput()
		if err != nil {
			return false
		}
		return strings.Contains(string(out), strconv.Itoa(pid))
	}
	return false
}

func TestSSRFPolicyBlocksMetadataAndInternalPorts(t *testing.T) {
	mgr := NewManager(59999)
	defer mgr.Close()

	blocked := []string{
		"http://169.254.169.254/latest/meta-data/",
		"http://metadata.google.internal/computeMetadata/v1/",
		"file:///C:/Windows/win.ini",
		"javascript:alert(1)",
		"http://127.0.0.1:8888/health",
		"http://127.0.0.1:59999/internal",
		"http://10.0.0.1/",
	}
	for _, u := range blocked {
		if _, err := mgr.ValidateURL(u); err == nil {
			t.Fatalf("expected SSRF policy to block %q", u)
		}
	}

	// Even when a test server on loopback is explicitly allowlisted, internal ports stay blocked.
	mgr.AllowLoopbackOrigin("http://127.0.0.1:54321")
	mgr.AllowLoopbackOrigin("http://127.0.0.1:8888")
	if _, err := mgr.ValidateURL("http://127.0.0.1:54321/ok"); err != nil {
		t.Fatalf("expected explicitly allowlisted safe loopback origin to pass, got %v", err)
	}
	if _, err := mgr.ValidateURL("http://127.0.0.1:8888/steal"); err == nil {
		t.Fatalf("expected internal port 8888 to stay blocked even if allowlisted")
	}

	// Open redirect -> cloud metadata must fail during CDP navigation.
	redirSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, "http://169.254.169.254/latest/meta-data/", http.StatusFound)
	}))
	defer redirSrv.Close()
	mgr.AllowLoopbackOrigin(redirSrv.URL)

	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	_, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "navigate",
		Url:            redirSrv.URL + "/bounce",
		TimeoutSeconds: 15,
	})
	if err == nil {
		t.Fatal("expected HTTP 302 open-redirect to 169.254.169.254 to be aborted")
	}
	if len(mgr.ActivePIDs()) != 0 {
		t.Fatalf("expected 0 active browser PIDs after redirect block, got %v", mgr.ActivePIDs())
	}
}

func TestHeadlessBrowserJSRenderClickEvalScreenshotAndZeroOrphans(t *testing.T) {
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write([]byte(`<!doctype html>
<html>
<head><title>Versus JS Fixture</title></head>
<body>
  <div id="app">loading</div>
  <button id="btn" type="button">Mutate</button>
  <script>
    window.__MAGIC = "DOM_JS_9941";
    const app = document.getElementById('app');
    app.textContent = "Rendered Dynamic Content: " + window.__MAGIC;
    document.getElementById('btn').addEventListener('click', () => {
      app.textContent = "CLICKED_STATE_4410";
      document.title = "Versus Clicked";
    });
  </script>
</body>
</html>`))
	}))
	defer ts.Close()

	mgr := NewManager()
	defer mgr.Close()
	mgr.AllowLoopbackOrigin(ts.URL)

	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()

	// 1. Navigate & extract JS-rendered DOM
	navResp, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "navigate",
		Url:            ts.URL,
		Selector:       "#app",
		TimeoutSeconds: 20,
	})
	if err != nil {
		t.Fatalf("navigate failed: %v", err)
	}
	if navResp.GetTitle() != "Versus JS Fixture" || !strings.Contains(navResp.GetTextContent(), "DOM_JS_9941") {
		t.Fatalf("expected JS-rendered DOM_JS_9941 text, got title=%q text=%q", navResp.GetTitle(), navResp.GetTextContent())
	}
	if len(mgr.ActivePIDs()) != 0 {
		t.Fatalf("expected 0 active PIDs after navigate, got %v", mgr.ActivePIDs())
	}

	// 2. Click selector & verify DOM mutation
	clickResp, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "click",
		Url:            ts.URL,
		Selector:       "#btn",
		TimeoutSeconds: 20,
	})
	if err != nil {
		t.Fatalf("click failed: %v", err)
	}
	if !strings.Contains(clickResp.GetHtmlSnippet(), "btn") && !strings.Contains(clickResp.GetTextContent(), "Mutate") {
		t.Fatalf("unexpected click response: %+v", clickResp)
	}
	// Also test evaluating click + reading mutated #app
	evalResp, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "evaluate",
		Url:            ts.URL,
		Script:         `(() => { document.getElementById('btn').click(); return { magic: window.__MAGIC, app: document.getElementById('app').textContent }; })()`,
		TimeoutSeconds: 20,
	})
	if err != nil {
		t.Fatalf("evaluate failed: %v", err)
	}
	var evalOut map[string]string
	if err := json.Unmarshal([]byte(evalResp.GetEvalResultJson()), &evalOut); err != nil {
		t.Fatalf("unmarshal eval_result_json: %v (raw=%q)", err, evalResp.GetEvalResultJson())
	}
	if evalOut["magic"] != "DOM_JS_9941" || evalOut["app"] != "CLICKED_STATE_4410" {
		t.Fatalf("unexpected evaluate result: %+v", evalOut)
	}

	// 3. Real PNG screenshot capture
	ssResp, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "screenshot",
		Url:            ts.URL,
		TimeoutSeconds: 20,
	})
	if err != nil {
		t.Fatalf("screenshot failed: %v", err)
	}
	pngHeader := []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'}
	if !bytes.HasPrefix(ssResp.GetScreenshotPng(), pngHeader) || len(ssResp.GetScreenshotPng()) < 500 {
		t.Fatalf("expected valid PNG screenshot bytes, got len=%d", len(ssResp.GetScreenshotPng()))
	}
	if len(mgr.ActivePIDs()) != 0 {
		t.Fatalf("expected 0 active PIDs after all actions, got %v", mgr.ActivePIDs())
	}
}

func TestBrowserTimeoutAndCancellationKillsProcess(t *testing.T) {
	slowSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case <-time.After(15 * time.Second):
		case <-r.Context().Done():
		}
		_, _ = w.Write([]byte("too late"))
	}))
	defer slowSrv.Close()

	mgr := NewManager()
	defer mgr.Close()
	mgr.AllowLoopbackOrigin(slowSrv.URL)

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()

	_, err := mgr.RunAction(ctx, &versusv1.BrowserActionRequest{
		Action:         "navigate",
		Url:            slowSrv.URL,
		TimeoutSeconds: 2,
	})
	if err == nil {
		t.Fatal("expected timeout error on slow page")
	}
	pids := mgr.ActivePIDs()
	if len(pids) != 0 {
		t.Fatalf("expected zero orphan PIDs after timeout/cancel, still tracking %v", pids)
	}
}
