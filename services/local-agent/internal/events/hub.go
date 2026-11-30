package events

import (
	"encoding/json"
	"sync"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

const (
	defaultBufferSize  = 64
	defaultHistorySize = 128
)

type subscriber struct {
	id        string
	sessionID string
	ch        chan *versusv1.AgentEvent
}

// Hub fans out real-time agent events simultaneously to gRPC streams and WebSocket clients.
type Hub struct {
	mu          sync.RWMutex
	subscribers map[string]*subscriber
	history     []*versusv1.AgentEvent
	maxHistory  int
}

func NewHub() *Hub {
	return &Hub{
		subscribers: make(map[string]*subscriber),
		history:     make([]*versusv1.AgentEvent, 0, defaultHistorySize),
		maxHistory:  defaultHistorySize,
	}
}

// Publish marshals payload into an AgentEvent and distributes it to matching subscribers.
func (h *Hub) Publish(topic, sessionID string, payload any) *versusv1.AgentEvent {
	raw := "{}"
	if payload != nil {
		if b, err := json.Marshal(payload); err == nil {
			raw = string(b)
		}
	}
	evt := &versusv1.AgentEvent{
		EventId:       uuid.NewString(),
		Topic:         topic,
		SessionId:     sessionID,
		TimestampUnix: time.Now().Unix(),
		PayloadJson:   raw,
	}

	h.mu.Lock()
	if len(h.history) >= h.maxHistory {
		h.history = append(h.history[1:], evt)
	} else {
		h.history = append(h.history, evt)
	}
	for _, sub := range h.subscribers {
		if sub.sessionID == "" || sessionID == "" || sub.sessionID == sessionID {
			select {
			case sub.ch <- evt:
			default:
				// Slow consumer dropped to prevent head-of-line blocking.
			}
		}
	}
	h.mu.Unlock()
	return evt
}

// Subscribe registers a listener optionally filtered by sessionID.
// The returned cancel function is idempotent and closes the event channel.
func (h *Hub) Subscribe(sessionID string) (<-chan *versusv1.AgentEvent, func()) {
	sub := &subscriber{
		id:        uuid.NewString(),
		sessionID: sessionID,
		ch:        make(chan *versusv1.AgentEvent, defaultBufferSize),
	}

	h.mu.Lock()
	h.subscribers[sub.id] = sub
	h.mu.Unlock()

	var once sync.Once
	cancel := func() {
		once.Do(func() {
			h.mu.Lock()
			if existing, ok := h.subscribers[sub.id]; ok {
				delete(h.subscribers, sub.id)
				close(existing.ch)
			}
			h.mu.Unlock()
		})
	}
	return sub.ch, cancel
}

// SubscriberCount returns the number of active live subscribers.
func (h *Hub) SubscriberCount() int {
	h.mu.RLock()
	defer h.mu.RUnlock()
	return len(h.subscribers)
}

// Recent returns a copy of the recent event history buffer.
func (h *Hub) Recent() []*versusv1.AgentEvent {
	h.mu.RLock()
	defer h.mu.RUnlock()
	out := make([]*versusv1.AgentEvent, len(h.history))
	copy(out, h.history)
	return out
}
