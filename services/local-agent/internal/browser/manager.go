package browser

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/gorilla/websocket"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

const (
	DefaultMaxConcurrent   = 3
	DefaultActionTimeout   = 25 * time.Second
	MaxActionTimeout       = 60 * time.Second
	maxExtractedTextBytes  = 256 * 1024
	maxExtractedHTMLBytes  = 128 * 1024
)

var devToolsListeningRe = regexp.MustCompile(`ws://127\.0\.0\.1:(\d+)/devtools/browser/[^\s]+`)

type cdpEnvelope struct {
	ID     int64           `json:"id,omitempty"`
	Method string          `json:"method,omitempty"`
	Params json.RawMessage `json:"params,omitempty"`
	Result json.RawMessage `json:"result,omitempty"`
	Error  *cdpError       `json:"error,omitempty"`
}

type cdpError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type cdpConn struct {
	ws      *websocket.Conn
	writeMu sync.Mutex
	nextID  atomic.Int64

	pendingMu sync.Mutex
	pending   map[int64]chan cdpEnvelope

	eventsMu sync.Mutex
	onEvent  func(method string, params json.RawMessage)

	closed chan struct{}
	once   sync.Once
}

func dialCDP(ctx context.Context, wsURL string) (*cdpConn, error) {
	dialer := websocket.Dialer{
		HandshakeTimeout: 8 * time.Second,
	}
	ws, _, err := dialer.DialContext(ctx, wsURL, nil)
	if err != nil {
		return nil, err
	}
	ws.SetReadLimit(32 << 20) // support full-page screenshots up to 32 MiB

	c := &cdpConn{
		ws:      ws,
		pending: make(map[int64]chan cdpEnvelope),
		closed:  make(chan struct{}),
	}
	go c.readLoop()
	return c, nil
}

func (c *cdpConn) SetEventHandler(fn func(method string, params json.RawMessage)) {
	c.eventsMu.Lock()
	c.onEvent = fn
	c.eventsMu.Unlock()
}

func (c *cdpConn) Close() {
	c.once.Do(func() {
		close(c.closed)
		_ = c.ws.Close()
		c.pendingMu.Lock()
		for id, ch := range c.pending {
			delete(c.pending, id)
			close(ch)
		}
		c.pendingMu.Unlock()
	})
}

func (c *cdpConn) readLoop() {
	defer c.Close()
	for {
		_, raw, err := c.ws.ReadMessage()
		if err != nil {
			return
		}
		var env cdpEnvelope
		if err := json.Unmarshal(raw, &env); err != nil {
			continue
		}
		if env.ID > 0 {
			c.pendingMu.Lock()
			ch, ok := c.pending[env.ID]
			if ok {
				delete(c.pending, env.ID)
			}
			c.pendingMu.Unlock()
			if ok {
				ch <- env
			}
			continue
		}
		if env.Method != "" {
			c.eventsMu.Lock()
			fn := c.onEvent
			c.eventsMu.Unlock()
			if fn != nil {
				fn(env.Method, env.Params)
			}
		}
	}
}

func (c *cdpConn) Call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	id := c.nextID.Add(1)
	ch := make(chan cdpEnvelope, 1)

	c.pendingMu.Lock()
	select {
	case <-c.closed:
		c.pendingMu.Unlock()
		return nil, errors.New("cdp connection closed")
	default:
	}
	c.pending[id] = ch
	c.pendingMu.Unlock()

	payload := map[string]any{
		"id":     id,
		"method": method,
	}
	if params != nil {
		payload["params"] = params
	}

	c.writeMu.Lock()
	_ = c.ws.SetWriteDeadline(time.Now().Add(8 * time.Second))
	err := c.ws.WriteJSON(payload)
	c.writeMu.Unlock()
	if err != nil {
		c.pendingMu.Lock()
		delete(c.pending, id)
		c.pendingMu.Unlock()
		return nil, err
	}

	select {
	case <-ctx.Done():
		c.pendingMu.Lock()
		delete(c.pending, id)
		c.pendingMu.Unlock()
		return nil, ctx.Err()
	case <-c.closed:
		return nil, errors.New("cdp connection closed during call")
	case env, ok := <-ch:
		if !ok {
			return nil, errors.New("cdp channel closed")
		}
		if env.Error != nil {
			return nil, fmt.Errorf("cdp %s error %d: %s", method, env.Error.Code, env.Error.Message)
		}
		return env.Result, nil
	}
}

// Manager supervises isolated headless Chromium/Edge sessions with strict timeouts,
// concurrency bounds, SSRF validation, and guaranteed zero-orphan process cleanup.
type Manager struct {
	sem               chan struct{}
	blockedLocalPorts []int

	mu                     sync.Mutex
	allowedLoopbackOrigins map[string]bool
	activePIDs             map[int]string
	closed                 bool
}

func NewManager(blockedLocalPorts ...int) *Manager {
	return &Manager{
		sem:                    make(chan struct{}, DefaultMaxConcurrent),
		blockedLocalPorts:      blockedLocalPorts,
		allowedLoopbackOrigins: ParseAllowedLoopbackEnv(),
		activePIDs:             make(map[int]string),
	}
}

// AllowLoopbackOrigin permits a specific non-internal loopback origin (used by local integration tests).
func (m *Manager) AllowLoopbackOrigin(rawOrigin string) {
	norm := NormalizeOrigin(rawOrigin)
	if norm == "" {
		return
	}
	m.mu.Lock()
	m.allowedLoopbackOrigins[norm] = true
	m.mu.Unlock()
}

func (m *Manager) ActivePIDs() []int {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]int, 0, len(m.activePIDs))
	for pid := range m.activePIDs {
		out = append(out, pid)
	}
	return out
}

func (m *Manager) ValidateURL(rawURL string) (*url.URL, error) {
	m.mu.Lock()
	allowedCopy := make(map[string]bool, len(m.allowedLoopbackOrigins))
	for k, v := range m.allowedLoopbackOrigins {
		allowedCopy[k] = v
	}
	m.mu.Unlock()
	return ValidateTargetURL(rawURL, m.blockedLocalPorts, allowedCopy)
}

// Close forcibly cleans up any active Chromium subprocesses.
func (m *Manager) Close() {
	m.mu.Lock()
	m.closed = true
	pids := make([]int, 0, len(m.activePIDs))
	dirs := make([]string, 0, len(m.activePIDs))
	for pid, dir := range m.activePIDs {
		pids = append(pids, pid)
		dirs = append(dirs, dir)
	}
	m.activePIDs = make(map[int]string)
	m.mu.Unlock()

	for _, pid := range pids {
		killProcessTree(pid)
	}
	for _, dir := range dirs {
		if dir != "" {
			_ = os.RemoveAll(dir)
		}
	}
}

func (m *Manager) RunAction(ctx context.Context, req *versusv1.BrowserActionRequest) (*versusv1.BrowserActionResponse, error) {
	m.mu.Lock()
	closed := m.closed
	m.mu.Unlock()
	if closed {
		return nil, errors.New("browser manager is closed")
	}

	action := strings.ToLower(strings.TrimSpace(req.GetAction()))
	if action == "" {
		action = "navigate"
	}
	switch action {
	case "navigate", "extract", "scrape", "screenshot", "click", "evaluate", "eval":
	default:
		return nil, fmt.Errorf("unsupported browser action %q", req.GetAction())
	}

	if _, err := m.ValidateURL(req.GetUrl()); err != nil {
		return nil, err
	}

	browserBin, err := findBrowserBinary()
	if err != nil {
		return nil, err
	}

	timeout := DefaultActionTimeout
	if req.GetTimeoutSeconds() > 0 {
		timeout = time.Duration(req.GetTimeoutSeconds()) * time.Second
		if timeout > MaxActionTimeout {
			timeout = MaxActionTimeout
		}
	}
	runCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	// Enforce bounded concurrency
	select {
	case m.sem <- struct{}{}:
		defer func() { <-m.sem }()
	case <-runCtx.Done():
		return nil, fmt.Errorf("browser concurrency queue timed out: %w", runCtx.Err())
	}

	profileDir, err := os.MkdirTemp("", "versus-chrome-*")
	if err != nil {
		return nil, fmt.Errorf("create temp browser profile: %w", err)
	}
	defer func() {
		_ = os.RemoveAll(profileDir)
	}()

	args := []string{
		"--headless=new",
		"--remote-debugging-port=0",
		"--user-data-dir=" + profileDir,
		"--no-first-run",
		"--no-default-browser-check",
		"--disable-gpu",
		"--disable-extensions",
		"--disable-background-networking",
		"--disable-sync",
		"--disable-default-apps",
		"--disable-component-update",
		"--mute-audio",
		"--window-size=1280,800",
		"--host-resolver-rules=MAP metadata.google.internal ~NOTFOUND",
		"about:blank",
	}

	cmd := exec.Command(browserBin, args...)
	stderrPipe, err := cmd.StderrPipe()
	if err != nil {
		return nil, fmt.Errorf("stderr pipe: %w", err)
	}
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("start headless browser (%s): %w", browserBin, err)
	}

	pid := cmd.Process.Pid
	m.mu.Lock()
	m.activePIDs[pid] = profileDir
	m.mu.Unlock()

	waitCh := make(chan error, 1)
	go func() {
		waitCh <- cmd.Wait()
	}()

	defer func() {
		killProcessTree(pid)
		select {
		case <-waitCh:
		case <-time.After(3 * time.Second):
		}
		m.mu.Lock()
		delete(m.activePIDs, pid)
		m.mu.Unlock()
		_ = os.RemoveAll(profileDir)
	}()

	debugPort, err := waitForDevToolsPort(runCtx, stderrPipe, profileDir)
	if err != nil {
		return nil, fmt.Errorf("browser DevTools startup failed: %w", err)
	}

	pageWSURL, err := resolvePageWSURL(runCtx, debugPort)
	if err != nil {
		return nil, fmt.Errorf("resolve CDP page target: %w", err)
	}

	cdp, err := dialCDP(runCtx, pageWSURL)
	if err != nil {
		return nil, fmt.Errorf("dial CDP websocket: %w", err)
	}
	defer cdp.Close()

	var (
		ssrfErrMu sync.Mutex
		ssrfErr   error
		loadOnce  sync.Once
		loadCh    = make(chan struct{})
	)
	recordSSRF := func(err error) {
		ssrfErrMu.Lock()
		if ssrfErr == nil {
			ssrfErr = err
		}
		ssrfErrMu.Unlock()
	}
	getSSRF := func() error {
		ssrfErrMu.Lock()
		defer ssrfErrMu.Unlock()
		return ssrfErr
	}

	cdp.SetEventHandler(func(method string, params json.RawMessage) {
		switch method {
		case "Page.loadEventFired":
			loadOnce.Do(func() { close(loadCh) })
		case "Fetch.requestPaused":
			var paused struct {
				RequestID string `json:"requestId"`
				Request   struct {
					URL string `json:"url"`
				} `json:"request"`
			}
			if err := json.Unmarshal(params, &paused); err != nil || paused.RequestID == "" {
				return
			}
			go func(reqID, reqURL string) {
				low := strings.ToLower(reqURL)
				if low == "about:blank" || strings.HasPrefix(low, "data:") || strings.HasPrefix(low, "blob:") {
					_, _ = cdp.Call(runCtx, "Fetch.continueRequest", map[string]any{"requestId": reqID})
					return
				}
				if _, valErr := m.ValidateURL(reqURL); valErr != nil {
					recordSSRF(valErr)
					_, _ = cdp.Call(runCtx, "Fetch.failRequest", map[string]any{
						"requestId":   reqID,
						"errorReason": "BlockedByClient",
					})
					return
				}
				_, _ = cdp.Call(runCtx, "Fetch.continueRequest", map[string]any{"requestId": reqID})
			}(paused.RequestID, paused.Request.URL)
		}
	})

	if _, err := cdp.Call(runCtx, "Page.enable", nil); err != nil {
		return nil, err
	}
	if _, err := cdp.Call(runCtx, "Runtime.enable", nil); err != nil {
		return nil, err
	}
	if _, err := cdp.Call(runCtx, "Fetch.enable", map[string]any{
		"patterns": []map[string]any{{"requestStage": "Request"}},
	}); err != nil {
		return nil, err
	}

	navRaw, err := cdp.Call(runCtx, "Page.navigate", map[string]any{"url": req.GetUrl()})
	if err != nil {
		if se := getSSRF(); se != nil {
			return nil, se
		}
		return nil, fmt.Errorf("Page.navigate: %w", err)
	}
	var navRes struct {
		ErrorText string `json:"errorText"`
	}
	_ = json.Unmarshal(navRaw, &navRes)
	if se := getSSRF(); se != nil {
		return nil, se
	}
	if navRes.ErrorText != "" {
		return nil, fmt.Errorf("navigation failed: %s", navRes.ErrorText)
	}

	// Wait for loadEventFired (or small settle fallback if already interactive)
	select {
	case <-loadCh:
	case <-time.After(8 * time.Second):
	case <-runCtx.Done():
		return nil, runCtx.Err()
	}

	// Wait for document.readyState and async client-rendered JS tick to finish
	if err := waitForJSReady(runCtx, cdp); err != nil {
		return nil, err
	}
	if se := getSSRF(); se != nil {
		return nil, se
	}

	// Handle click action if requested
	if action == "click" {
		sel := strings.TrimSpace(req.GetSelector())
		if sel == "" {
			return nil, errors.New("selector is required for click action")
		}
		clickJS := fmt.Sprintf(`(() => {
			const el = document.querySelector(%s);
			if (!el) return { found: false };
			el.click();
			return { found: true };
		})()`, strconv.Quote(sel))
		resAny, err := evalJSONValue(runCtx, cdp, clickJS)
		if err != nil {
			return nil, fmt.Errorf("click evaluate: %w", err)
		}
		if mRes, ok := resAny.(map[string]any); ok {
			if found, _ := mRes["found"].(bool); !found {
				return nil, fmt.Errorf("selector %q not found on page", sel)
			}
		}
		// Give event handlers / fetches time to settle after click
		select {
		case <-time.After(150 * time.Millisecond):
		case <-runCtx.Done():
			return nil, runCtx.Err()
		}
	}

	var evalJSONStr string
	if action == "evaluate" || action == "eval" || strings.TrimSpace(req.GetScript()) != "" {
		scriptSrc := strings.TrimSpace(req.GetScript())
		if scriptSrc == "" {
			return nil, errors.New("script is required for evaluate action")
		}
		val, err := evalJSONValue(runCtx, cdp, scriptSrc)
		if err != nil {
			return nil, fmt.Errorf("evaluate script failed: %w", err)
		}
		enc, _ := json.Marshal(val)
		evalJSONStr = string(enc)
	}

	// Extract rendered title, final URL, text_content, and html_snippet
	selArg := strconv.Quote(strings.TrimSpace(req.GetSelector()))
	extractJS := fmt.Sprintf(`(() => {
		const sel = %s;
		let target = sel ? document.querySelector(sel) : null;
		const textNode = target || document.body || document.documentElement;
		const htmlNode = target || document.documentElement;
		return {
			title: document.title || '',
			final_url: window.location.href || '',
			text_content: textNode ? (textNode.innerText || textNode.textContent || '') : '',
			html_snippet: htmlNode ? (htmlNode.outerHTML || '') : ''
		};
	})()`, selArg)

	extAny, err := evalJSONValue(runCtx, cdp, extractJS)
	if err != nil {
		return nil, fmt.Errorf("extract rendered DOM failed: %w", err)
	}
	extMap, _ := extAny.(map[string]any)
	finalURL, _ := extMap["final_url"].(string)
	if finalURL != "" && !strings.EqualFold(finalURL, "about:blank") {
		if _, valErr := m.ValidateURL(finalURL); valErr != nil {
			return nil, valErr
		}
	}

	title, _ := extMap["title"].(string)
	textContent, _ := extMap["text_content"].(string)
	htmlSnippet, _ := extMap["html_snippet"].(string)

	textContent = truncateString(strings.TrimSpace(textContent), maxExtractedTextBytes)
	htmlSnippet = truncateString(strings.TrimSpace(htmlSnippet), maxExtractedHTMLBytes)

	var screenshotBytes []byte
	if action == "screenshot" {
		ssRaw, err := cdp.Call(runCtx, "Page.captureScreenshot", map[string]any{"format": "png"})
		if err != nil {
			return nil, fmt.Errorf("capture screenshot failed: %w", err)
		}
		var ssRes struct {
			Data string `json:"data"`
		}
		if err := json.Unmarshal(ssRaw, &ssRes); err != nil {
			return nil, fmt.Errorf("decode screenshot payload: %w", err)
		}
		screenshotBytes, err = base64.StdEncoding.DecodeString(ssRes.Data)
		if err != nil {
			return nil, fmt.Errorf("decode screenshot base64: %w", err)
		}
	}

	if se := getSSRF(); se != nil {
		return nil, se
	}

	return &versusv1.BrowserActionResponse{
		Title:          title,
		FinalUrl:       finalURL,
		TextContent:    textContent,
		HtmlSnippet:    htmlSnippet,
		ScreenshotPng:  screenshotBytes,
		EvalResultJson: evalJSONStr,
	}, nil
}

func waitForJSReady(ctx context.Context, cdp *cdpConn) error {
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		val, err := evalJSONValue(ctx, cdp, `document.readyState`)
		if err == nil {
			if st, _ := val.(string); st == "complete" {
				break
			}
		}
		select {
		case <-time.After(40 * time.Millisecond):
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	// Settle microtasks / short setTimeout(..., 0-100ms) client renders
	select {
	case <-time.After(120 * time.Millisecond):
	case <-ctx.Done():
		return ctx.Err()
	}
	return nil
}

func evalJSONValue(ctx context.Context, cdp *cdpConn, expr string) (any, error) {
	raw, err := cdp.Call(ctx, "Runtime.evaluate", map[string]any{
		"expression":    expr,
		"awaitPromise":  true,
		"returnByValue": true,
	})
	if err != nil {
		return nil, err
	}
	var evalRes struct {
		Result struct {
			Type        string `json:"type"`
			Subtype     string `json:"subtype"`
			Value       any    `json:"value"`
			Description string `json:"description"`
		} `json:"result"`
		ExceptionDetails *struct {
			Text      string `json:"text"`
			Exception struct {
				Description string `json:"description"`
			} `json:"exception"`
		} `json:"exceptionDetails"`
	}
	if err := json.Unmarshal(raw, &evalRes); err != nil {
		return nil, err
	}
	if evalRes.ExceptionDetails != nil {
		msg := evalRes.ExceptionDetails.Exception.Description
		if msg == "" {
			msg = evalRes.ExceptionDetails.Text
		}
		return nil, fmt.Errorf("js exception: %s", msg)
	}
	return evalRes.Result.Value, nil
}

func waitForDevToolsPort(ctx context.Context, stderr io.Reader, profileDir string) (int, error) {
	portCh := make(chan int, 1)
	go func() {
		sc := bufio.NewScanner(stderr)
		for sc.Scan() {
			line := sc.Text()
			if m := devToolsListeningRe.FindStringSubmatch(line); len(m) >= 2 {
				if p, err := strconv.Atoi(m[1]); err == nil && p > 0 {
					select {
					case portCh <- p:
					default:
					}
					return
				}
			}
		}
	}()

	activePortFile := filepath.Join(profileDir, "DevToolsActivePort")
	ticker := time.NewTicker(40 * time.Millisecond)
	defer ticker.Stop()

	for {
		select {
		case p := <-portCh:
			return p, nil
		case <-ticker.C:
			if raw, err := os.ReadFile(activePortFile); err == nil {
				lines := strings.Fields(string(raw))
				if len(lines) >= 1 {
					if p, convErr := strconv.Atoi(strings.TrimSpace(lines[0])); convErr == nil && p > 0 {
						return p, nil
					}
				}
			}
		case <-ctx.Done():
			return 0, ctx.Err()
		}
	}
}

func resolvePageWSURL(ctx context.Context, debugPort int) (string, error) {
	client := &http.Client{Timeout: 3 * time.Second}
	listURL := fmt.Sprintf("http://127.0.0.1:%d/json/list", debugPort)

	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, listURL, nil)
		if err != nil {
			return "", err
		}
		resp, err := client.Do(req)
		if err == nil {
			var targets []struct {
				Type                 string `json:"type"`
				WebSocketDebuggerURL string `json:"webSocketDebuggerUrl"`
			}
			_ = json.NewDecoder(resp.Body).Decode(&targets)
			_ = resp.Body.Close()
			for _, t := range targets {
				if t.Type == "page" && strings.HasPrefix(t.WebSocketDebuggerURL, "ws://") {
					return t.WebSocketDebuggerURL, nil
				}
			}
		}

		// Try creating a fresh tab target via PUT /json/new?about:blank
		newURL := fmt.Sprintf("http://127.0.0.1:%d/json/new?about:blank", debugPort)
		putReq, _ := http.NewRequestWithContext(ctx, http.MethodPut, newURL, nil)
		if putResp, putErr := client.Do(putReq); putErr == nil {
			var created struct {
				WebSocketDebuggerURL string `json:"webSocketDebuggerUrl"`
			}
			_ = json.NewDecoder(putResp.Body).Decode(&created)
			_ = putResp.Body.Close()
			if strings.HasPrefix(created.WebSocketDebuggerURL, "ws://") {
				return created.WebSocketDebuggerURL, nil
			}
		}

		select {
		case <-time.After(50 * time.Millisecond):
		case <-ctx.Done():
			return "", ctx.Err()
		}
	}
	return "", errors.New("timed out finding CDP page target")
}

func findBrowserBinary() (string, error) {
	for _, envName := range []string{"VERSUS_CHROME_PATH", "CHROME_EXECUTABLE_PATH"} {
		if p := strings.TrimSpace(os.Getenv(envName)); p != "" {
			if st, err := os.Stat(p); err == nil && !st.IsDir() {
				return p, nil
			}
		}
	}

	var candidates []string
	if runtime.GOOS == "windows" {
		localApp := os.Getenv("LOCALAPPDATA")
		progFiles := os.Getenv("PROGRAMFILES")
		progFilesX86 := os.Getenv("PROGRAMFILES(X86)")
		candidates = append(candidates,
			`C:\Program Files\Google\Chrome\Application\chrome.exe`,
			`C:\Program Files (x86)\Google\Chrome\Application\chrome.exe`,
			filepath.Join(progFiles, `Google\Chrome\Application\chrome.exe`),
			filepath.Join(progFilesX86, `Google\Chrome\Application\chrome.exe`),
			filepath.Join(localApp, `Google\Chrome\Application\chrome.exe`),
			`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`,
			`C:\Program Files\Microsoft\Edge\Application\msedge.exe`,
			filepath.Join(progFiles, `Microsoft\Edge\Application\msedge.exe`),
			filepath.Join(progFilesX86, `Microsoft\Edge\Application\msedge.exe`),
		)
	} else {
		candidates = append(candidates,
			"google-chrome",
			"chromium",
			"chromium-browser",
			"/usr/bin/google-chrome",
			"/usr/bin/chromium",
			"/usr/bin/chromium-browser",
			"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
		)
	}

	for _, c := range candidates {
		if strings.TrimSpace(c) == "" {
			continue
		}
		if filepath.IsAbs(c) {
			if st, err := os.Stat(c); err == nil && !st.IsDir() {
				return c, nil
			}
		} else if resolved, err := exec.LookPath(c); err == nil {
			return resolved, nil
		}
	}
	return "", errors.New("no Chrome/Chromium/Edge binary found (set VERSUS_CHROME_PATH)")
}

func killProcessTree(pid int) {
	if pid <= 0 {
		return
	}
	if runtime.GOOS == "windows" {
		_ = exec.Command("taskkill", "/F", "/T", "/PID", strconv.Itoa(pid)).Run()
	}
	if proc, err := os.FindProcess(pid); err == nil {
		_ = proc.Kill()
	}
}

func truncateString(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	return s[:maxBytes]
}
