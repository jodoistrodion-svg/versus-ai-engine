package server

import (
	"encoding/json"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

type wsInboundFrame struct {
	Type      string          `json:"type"`
	Topic     string          `json:"topic,omitempty"`
	SessionID string          `json:"session_id,omitempty"`
	Payload   json.RawMessage `json:"payload,omitempty"`
}

type wsOutboundFrame struct {
	Type          string          `json:"type"`
	EventID       string          `json:"event_id,omitempty"`
	Topic         string          `json:"topic,omitempty"`
	SessionID     string          `json:"session_id,omitempty"`
	TimestampUnix int64           `json:"timestamp_unix"`
	Payload       json.RawMessage `json:"payload,omitempty"`
}

// WSServer serves local HTTP health checks and authenticated real-time WebSocket connections.
type WSServer struct {
	version   string
	startedAt time.Time
	token     string
	store     *storage.Store
	vault     *secrets.Vault
	hub       *events.Hub
	upgrader  websocket.Upgrader
}

func NewWSServer(version, token string, store *storage.Store, vault *secrets.Vault, hub *events.Hub) *WSServer {
	s := &WSServer{
		version:   version,
		startedAt: time.Now(),
		token:     token,
		store:     store,
		vault:     vault,
		hub:       hub,
	}
	s.upgrader = websocket.Upgrader{
		ReadBufferSize:  4096,
		WriteBufferSize: 4096,
		CheckOrigin: func(r *http.Request) bool {
			return isAllowedLoopbackOrigin(r)
		},
	}
	return s
}

func (s *WSServer) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", s.handleHealthz)
	mux.HandleFunc("/ws", s.handleWS)
	return mux
}

func (s *WSServer) handleHealthz(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	journalMode, err := s.store.JournalMode(r.Context())
	if err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusServiceUnavailable)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status": "degraded",
			"error":  err.Error(),
		})
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"service":             "versus-local-agent",
		"version":             s.version,
		"status":              "healthy",
		"uptime_seconds":      int64(time.Since(s.startedAt).Seconds()),
		"sqlite_journal_mode": journalMode,
		"secrets_backend":     s.vault.Backend(),
		"active_subscribers":  s.hub.SubscriberCount(),
	})
}

func (s *WSServer) handleWS(w http.ResponseWriter, r *http.Request) {
	if !isAllowedLoopbackOrigin(r) {
		http.Error(w, "forbidden origin", http.StatusForbidden)
		return
	}
	if !tokenMatches(s.token, extractHTTPToken(r)) {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}

	conn, err := s.upgrader.Upgrade(w, r, nil)
	if err != nil {
		return
	}
	defer conn.Close()

	sessionID := strings.TrimSpace(r.URL.Query().Get("session_id"))
	eventCh, cancelSub := s.hub.Subscribe(sessionID)
	defer cancelSub()

	var writeMu sync.Mutex
	writeJSON := func(frame wsOutboundFrame) error {
		writeMu.Lock()
		defer writeMu.Unlock()
		_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
		return conn.WriteJSON(frame)
	}

	// Emit welcome frame on connect.
	if err := writeJSON(wsOutboundFrame{
		Type:          "connected",
		Topic:         "agent.connected",
		SessionID:     sessionID,
		TimestampUnix: time.Now().Unix(),
		Payload:       json.RawMessage(`{"service":"versus-local-agent","status":"ready"}`),
	}); err != nil {
		return
	}

	done := make(chan struct{})
	var closeDone sync.Once
	signalDone := func() { closeDone.Do(func() { close(done) }) }

	// Outbound event + keepalive pump.
	go func() {
		ticker := time.NewTicker(25 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-done:
				return
			case evt, ok := <-eventCh:
				if !ok {
					return
				}
				if err := writeJSON(agentEventToFrame(evt)); err != nil {
					signalDone()
					return
				}
			case <-ticker.C:
				writeMu.Lock()
				_ = conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
				err := conn.WriteMessage(websocket.PingMessage, nil)
				writeMu.Unlock()
				if err != nil {
					signalDone()
					return
				}
			}
		}
	}()

	conn.SetReadLimit(1 << 20) // 1 MiB max frame
	_ = conn.SetReadDeadline(time.Now().Add(65 * time.Second))
	conn.SetPongHandler(func(string) error {
		return conn.SetReadDeadline(time.Now().Add(65 * time.Second))
	})

	for {
		var frame wsInboundFrame
		if err := conn.ReadJSON(&frame); err != nil {
			signalDone()
			return
		}
		_ = conn.SetReadDeadline(time.Now().Add(65 * time.Second))

		switch strings.ToLower(strings.TrimSpace(frame.Type)) {
		case "ping":
			if err := writeJSON(wsOutboundFrame{
				Type:          "pong",
				TimestampUnix: time.Now().Unix(),
				Payload:       json.RawMessage(`{"ok":true}`),
			}); err != nil {
				signalDone()
				return
			}
		case "publish":
			topic := strings.TrimSpace(frame.Topic)
			if topic == "" {
				continue
			}
			var decoded any = map[string]any{}
			if len(frame.Payload) > 0 {
				_ = json.Unmarshal(frame.Payload, &decoded)
			}
			targetSession := strings.TrimSpace(frame.SessionID)
			if targetSession == "" {
				targetSession = sessionID
			}
			s.hub.Publish(topic, targetSession, decoded)
		}
	}
}

func agentEventToFrame(evt *versusv1.AgentEvent) wsOutboundFrame {
	payload := json.RawMessage(evt.GetPayloadJson())
	if !json.Valid(payload) {
		payload = json.RawMessage(`{}`)
	}
	return wsOutboundFrame{
		Type:          "event",
		EventID:       evt.GetEventId(),
		Topic:         evt.GetTopic(),
		SessionID:     evt.GetSessionId(),
		TimestampUnix: evt.GetTimestampUnix(),
		Payload:       payload,
	}
}
