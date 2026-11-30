package server

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/federation"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/search"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/store"
)

type HTTPWSServer struct {
	version   string
	startedAt time.Time
	fed       *federation.Client
	searcher  *search.Searcher
	authSvc   *auth.Service
	upgrader  websocket.Upgrader
}

func NewHTTPWSServer(version string, fed *federation.Client, searcher *search.Searcher, authSvc *auth.Service) *HTTPWSServer {
	return &HTTPWSServer{
		version:   version,
		startedAt: time.Now(),
		fed:       fed,
		searcher:  searcher,
		authSvc:   authSvc,
		upgrader: websocket.Upgrader{
			ReadBufferSize:  4096,
			WriteBufferSize: 4096,
			CheckOrigin: func(r *http.Request) bool {
				return true
			},
		},
	}
}

func (s *HTTPWSServer) Handler() http.Handler {
	mux := http.NewServeMux()

	// Public routes ONLY: health probes and /auth/* OAuth / token endpoints.
	mux.HandleFunc("/health", s.handleHealthz)
	mux.HandleFunc("/healthz", s.handleHealthz)
	mux.HandleFunc("/auth/google/start", s.handleGoogleStart)
	mux.HandleFunc("/auth/google/callback", s.handleGoogleCallback)
	mux.HandleFunc("/auth/oauth/exchange", s.handleOAuthExchange)
	mux.HandleFunc("/auth/login", s.handlePasswordLogin)
	mux.HandleFunc("/auth/register", s.handlePasswordRegister)
	mux.HandleFunc("/auth/token/refresh", s.handleTokenRefresh)
	mux.HandleFunc("/auth/token/revoke", s.handleTokenRevoke)

	// 100% locked-down authenticated routes (Bearer EdDSA JWT required).
	mux.Handle("/v1/providers", s.requireJWT(http.HandlerFunc(s.handleProviders)))
	mux.Handle("/v1/models", s.requireJWT(http.HandlerFunc(s.handleModels)))
	mux.Handle("/v1/chat/completions", s.requireJWT(http.HandlerFunc(s.handleChatCompletions)))
	mux.Handle("/v1/embeddings", s.requireJWT(http.HandlerFunc(s.handleEmbeddings)))
	mux.Handle("/v1/search", s.requireJWT(http.HandlerFunc(s.handleSearch)))
	mux.Handle("/v1/auth/me", s.requireJWT(http.HandlerFunc(s.handleAuthMe)))
	mux.Handle("/v1/sync/messages", s.requireJWT(http.HandlerFunc(s.handleSyncMessages)))
	mux.Handle("/ws", s.requireJWT(http.HandlerFunc(s.handleWS)))

	return mux
}

func (s *HTTPWSServer) requireJWT(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		tok, ok := extractHTTPBearerOrQuery(r)
		if !ok {
			writeJSONError(w, http.StatusUnauthorized, "missing Bearer access token")
			return
		}
		claims, err := s.authSvc.JWT().VerifyAccessToken(tok)
		if err != nil {
			writeJSONError(w, http.StatusUnauthorized, "invalid or expired access token: "+err.Error())
			return
		}
		next.ServeHTTP(w, r.WithContext(ContextWithClaims(r.Context(), claims)))
	})
}

func writeJSONError(w http.ResponseWriter, code int, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(map[string]any{"error": msg})
}

func (s *HTTPWSServer) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	fedHealth, err := s.fed.Health(r.Context())
	resp := map[string]any{
		"service":            "versus-cloud-gateway",
		"version":            s.version,
		"uptime_seconds":     int64(time.Since(s.startedAt).Seconds()),
		"federation_healthy": err == nil && fedHealth != nil && fedHealth.Status == "healthy",
	}
	w.Header().Set("Content-Type", "application/json")
	if err != nil {
		resp["status"] = "degraded"
		resp["federation_error"] = err.Error()
		w.WriteHeader(http.StatusServiceUnavailable)
		_ = json.NewEncoder(w).Encode(resp)
		return
	}
	resp["status"] = "healthy"
	resp["federation_total_providers"] = fedHealth.TotalProviders
	resp["federation_active_keys"] = fedHealth.ActiveKeys
	_ = json.NewEncoder(w).Encode(resp)
}

func (s *HTTPWSServer) handleGoogleStart(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	qp := r.URL.Query()
	redir := strings.TrimSpace(qp.Get("redirect_uri"))
	clientCB := strings.TrimSpace(qp.Get("client_callback"))
	authURL, state, err := s.authSvc.StartOAuthFlow(r.Context(), "google", redir, clientCB)
	if err != nil {
		writeJSONError(w, http.StatusBadRequest, err.Error())
		return
	}
	if qp.Get("redirect") == "1" {
		http.Redirect(w, r, authURL, http.StatusFound)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"authorize_url": authURL,
		"state":         state,
	})
}

func (s *HTTPWSServer) handleGoogleCallback(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	qp := r.URL.Query()
	if oauthErr := strings.TrimSpace(qp.Get("error")); oauthErr != "" {
		writeJSONError(w, http.StatusBadRequest, "google oauth error: "+oauthErr)
		return
	}
	state := strings.TrimSpace(qp.Get("state"))
	code := strings.TrimSpace(qp.Get("code"))
	if state == "" || code == "" {
		writeJSONError(w, http.StatusBadRequest, "missing state or code")
		return
	}

	pair, clientCB, err := s.authSvc.HandleOAuthCallback(r.Context(), "google", state, code, r.UserAgent())
	if err != nil {
		// If desktop initiated PKCE locally (so Gateway did not create this state), forward code+state cleanly via custom protocol deep-link.
		if errors.Is(err, store.ErrPKCEStateInvalid) &&
			(strings.Contains(r.Header.Get("Accept"), "text/html") || qp.Get("client") == "desktop") {
			target := "versusai://auth/callback?code=" + url.QueryEscape(code) + "&state=" + url.QueryEscape(state)
			http.Redirect(w, r, target, http.StatusFound)
			return
		}
		writeJSONError(w, http.StatusUnauthorized, err.Error())
		return
	}
	if strings.HasPrefix(clientCB, "versusai://") || strings.HasPrefix(clientCB, "versus://") {
		sep := "?"
		if strings.Contains(clientCB, "?") {
			sep = "&"
		}
		target := clientCB + sep + "status=ok&email=" + url.QueryEscape(pair.GetUser().GetEmail())
		http.Redirect(w, r, target, http.StatusFound)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(pair)
}

func (s *HTTPWSServer) handlePasswordLogin(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var payload struct {
		Login      string `json:"login"`
		Password   string `json:"password"`
		DeviceName string `json:"device_name"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload); err != nil {
		writeJSONError(w, http.StatusBadRequest, "invalid json: "+err.Error())
		return
	}
	pair, err := s.authSvc.LoginPassword(r.Context(), payload.Login, payload.Password, payload.DeviceName)
	if err != nil {
		writeJSONError(w, http.StatusUnauthorized, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(pair)
}

func (s *HTTPWSServer) handlePasswordRegister(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var payload struct {
		Username   string `json:"username"`
		Email      string `json:"email"`
		Password   string `json:"password"`
		DeviceName string `json:"device_name"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload); err != nil {
		writeJSONError(w, http.StatusBadRequest, "invalid json: "+err.Error())
		return
	}
	pair, err := s.authSvc.RegisterPassword(r.Context(), payload.Username, payload.Email, payload.Password, payload.DeviceName)
	if err != nil {
		code := http.StatusBadRequest
		if errors.Is(err, store.ErrUserAlreadyExists) {
			code = http.StatusConflict
		}
		writeJSONError(w, code, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(pair)
}

func (s *HTTPWSServer) handleOAuthExchange(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var payload struct {
		Provider     string `json:"provider"`
		Code         string `json:"code"`
		CodeVerifier string `json:"code_verifier"`
		RedirectURI  string `json:"redirect_uri"`
		DeviceName   string `json:"device_name"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload); err != nil {
		writeJSONError(w, http.StatusBadRequest, "invalid json: "+err.Error())
		return
	}
	if strings.TrimSpace(payload.Provider) == "" {
		payload.Provider = "google"
	}
	pair, err := s.authSvc.ExchangeOAuthCode(r.Context(), &versusv1.ExchangeOAuthCodeRequest{
		Provider:     payload.Provider,
		Code:         payload.Code,
		CodeVerifier: payload.CodeVerifier,
		RedirectUri:  payload.RedirectURI,
		DeviceName:   payload.DeviceName,
	})
	if err != nil {
		writeJSONError(w, http.StatusUnauthorized, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(pair)
}

func (s *HTTPWSServer) handleTokenRefresh(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var payload struct {
		RefreshToken string `json:"refresh_token"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload); err != nil {
		writeJSONError(w, http.StatusBadRequest, "invalid json: "+err.Error())
		return
	}
	pair, err := s.authSvc.RefreshSession(r.Context(), payload.RefreshToken)
	if err != nil {
		writeJSONError(w, http.StatusUnauthorized, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(pair)
}

func (s *HTTPWSServer) handleTokenRevoke(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	tok, ok := extractHTTPBearerOrQuery(r)
	if !ok {
		writeJSONError(w, http.StatusUnauthorized, "Bearer access token required")
		return
	}
	claims, err := s.authSvc.JWT().VerifyAccessToken(tok)
	if err != nil {
		writeJSONError(w, http.StatusUnauthorized, "invalid access token")
		return
	}
	var payload struct {
		RefreshToken string `json:"refresh_token"`
		RevokeAll    bool   `json:"revoke_all"`
	}
	_ = json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload)
	revoked, err := s.authSvc.RevokeSession(r.Context(), claims.Sub, payload.RefreshToken, payload.RevokeAll)
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"revoked": revoked})
}

func (s *HTTPWSServer) handleAuthMe(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	claims, _ := ClaimsFromContext(r.Context())
	u, err := s.authSvc.Store().GetUserByID(r.Context(), claims.Sub)
	if err != nil {
		writeJSONError(w, http.StatusNotFound, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(u)
}

func (s *HTTPWSServer) handleSyncMessages(w http.ResponseWriter, r *http.Request) {
	claims, _ := ClaimsFromContext(r.Context())
	if r.Method != http.MethodPost && r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var req versusv1.SyncMessagesRequest
	if r.Method == http.MethodGet {
		qp := r.URL.Query()
		req.SessionId = strings.TrimSpace(qp.Get("session_id"))
		if v, err := strconv.ParseInt(qp.Get("since_unix"), 10, 64); err == nil {
			req.SinceUnix = v
		}
	} else {
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20)).Decode(&req); err != nil {
			writeJSONError(w, http.StatusBadRequest, "invalid json: "+err.Error())
			return
		}
	}
	msgs, err := s.authSvc.Store().SyncMessages(r.Context(), claims.Sub, req.GetSessionId(), req.GetSinceUnix(), req.GetPushMessages())
	if err != nil {
		writeJSONError(w, http.StatusInternalServerError, err.Error())
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(&versusv1.SyncMessagesResponse{
		Messages:       msgs,
		ServerTimeUnix: time.Now().Unix(),
	})
}

func (s *HTTPWSServer) handleProviders(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	providers, err := s.fed.ListProviders(r.Context())
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"total":     len(providers),
		"providers": providers,
	})
}

func (s *HTTPWSServer) handleModels(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	models, err := s.fed.ListModels(r.Context())
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"object": "list",
		"data":   models,
	})
}

func (s *HTTPWSServer) handleChatCompletions(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	claims, _ := ClaimsFromContext(r.Context())
	if err := s.authSvc.Store().ConsumeTokenQuota(r.Context(), claims.Sub, 1); err != nil {
		if errors.Is(err, store.ErrQuotaExceeded) {
			writeJSONError(w, http.StatusTooManyRequests, err.Error())
			return
		}
		writeJSONError(w, http.StatusInternalServerError, err.Error())
		return
	}
	var payload struct {
		Model       string `json:"model"`
		Messages    []struct {
			Role    string `json:"role"`
			Content string `json:"content"`
		} `json:"messages"`
		Temperature float64 `json:"temperature"`
		MaxTokens   int32   `json:"max_tokens"`
		ClientEnv   string  `json:"client_env"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20)).Decode(&payload); err != nil {
		http.Error(w, "invalid json body: "+err.Error(), http.StatusBadRequest)
		return
	}
	if len(payload.Messages) == 0 {
		http.Error(w, "messages must not be empty", http.StatusBadRequest)
		return
	}

	protoMsgs := make([]*versusv1.ChatMessage, 0, len(payload.Messages))
	for _, m := range payload.Messages {
		protoMsgs = append(protoMsgs, &versusv1.ChatMessage{
			Role:    m.Role,
			Content: m.Content,
		})
	}
	result, err := s.fed.ChatCompletion(r.Context(), &versusv1.ChatCompletionRequest{
		Model:       payload.Model,
		Messages:    protoMsgs,
		Temperature: payload.Temperature,
		MaxTokens:   payload.MaxTokens,
		ClientEnv:   payload.ClientEnv,
	})
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	if extraTokens := int64(result.PromptTokens + result.CompletionTokens - 1); extraTokens > 0 {
		_ = s.authSvc.Store().ConsumeTokenQuota(context.Background(), claims.Sub, extraTokens)
	}
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write(result.RawPayload)
}

func (s *HTTPWSServer) handleEmbeddings(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	var payload struct {
		Input      json.RawMessage `json:"input"`
		Model      string          `json:"model"`
		Dimensions int             `json:"dimensions"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4<<20)).Decode(&payload); err != nil {
		http.Error(w, "invalid json body: "+err.Error(), http.StatusBadRequest)
		return
	}
	var texts []string
	var single string
	if err := json.Unmarshal(payload.Input, &single); err == nil {
		if strings.TrimSpace(single) != "" {
			texts = []string{single}
		}
	} else {
		var arr []string
		if err := json.Unmarshal(payload.Input, &arr); err == nil {
			for _, t := range arr {
				if strings.TrimSpace(t) != "" {
					texts = append(texts, t)
				}
			}
		}
	}
	if len(texts) == 0 {
		http.Error(w, "input must not be empty", http.StatusBadRequest)
		return
	}
	res, err := s.fed.Embeddings(r.Context(), texts, payload.Model, payload.Dimensions)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_, _ = w.Write(res.RawPayload)
}

func (s *HTTPWSServer) handleSearch(w http.ResponseWriter, r *http.Request) {
	if s.searcher == nil {
		http.Error(w, "web search not configured", http.StatusServiceUnavailable)
		return
	}
	req := &versusv1.WebSearchRequest{}
	switch r.Method {
	case http.MethodGet:
		qp := r.URL.Query()
		req.Query = strings.TrimSpace(qp.Get("q"))
		if req.Query == "" {
			req.Query = strings.TrimSpace(qp.Get("query"))
		}
		if mr, err := strconv.Atoi(qp.Get("max_results")); err == nil && mr > 0 {
			req.MaxResults = int32(mr)
		}
		req.Language = strings.TrimSpace(qp.Get("language"))
		if eng := strings.TrimSpace(qp.Get("engines")); eng != "" {
			for _, part := range strings.Split(eng, ",") {
				if p := strings.TrimSpace(part); p != "" {
					req.Engines = append(req.Engines, p)
				}
			}
		}
	case http.MethodPost:
		var payload struct {
			Query      string   `json:"query"`
			MaxResults int32    `json:"max_results"`
			Engines    []string `json:"engines"`
			Language   string   `json:"language"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&payload); err != nil {
			http.Error(w, "invalid json body: "+err.Error(), http.StatusBadRequest)
			return
		}
		req.Query = strings.TrimSpace(payload.Query)
		req.MaxResults = payload.MaxResults
		req.Engines = payload.Engines
		req.Language = strings.TrimSpace(payload.Language)
	default:
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if req.Query == "" {
		http.Error(w, "query is required", http.StatusBadRequest)
		return
	}
	resp, err := s.searcher.Search(r.Context(), req)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadGateway)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(resp)
}

func (s *HTTPWSServer) handleWS(w http.ResponseWriter, r *http.Request) {
	claims, _ := ClaimsFromContext(r.Context())
	conn, err := s.upgrader.Upgrade(w, r, nil)
	if err != nil {
		return
	}
	defer conn.Close()

	var writeMu sync.Mutex
	writeJSON := func(v any) error {
		writeMu.Lock()
		defer writeMu.Unlock()
		_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
		return conn.WriteJSON(v)
	}

	if err := writeJSON(map[string]any{
		"type":           "connected",
		"service":        "versus-cloud-gateway",
		"version":        s.version,
		"user_id":        claims.Sub,
		"timestamp_unix": time.Now().Unix(),
	}); err != nil {
		return
	}

	conn.SetReadLimit(1 << 20)
	for {
		var frame struct {
			Type string `json:"type"`
		}
		if err := conn.ReadJSON(&frame); err != nil {
			return
		}
		switch strings.ToLower(strings.TrimSpace(frame.Type)) {
		case "ping":
			if err := writeJSON(map[string]any{
				"type":           "pong",
				"timestamp_unix": time.Now().Unix(),
			}); err != nil {
				return
			}
		case "health":
			fedHealth, err := s.fed.Health(r.Context())
			payload := map[string]any{
				"type":               "health",
				"timestamp_unix":     time.Now().Unix(),
				"federation_healthy": err == nil && fedHealth != nil && fedHealth.Status == "healthy",
			}
			if fedHealth != nil {
				payload["federation_total_providers"] = fedHealth.TotalProviders
			}
			if err != nil {
				payload["error"] = err.Error()
			}
			if err := writeJSON(payload); err != nil {
				return
			}
		}
	}
}
