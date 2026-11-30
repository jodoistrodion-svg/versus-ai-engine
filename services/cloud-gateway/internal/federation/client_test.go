package federation

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"reflect"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

func TestChatCompletionStreamForwardsSSEImmediatelyAndReturnsMetadata(t *testing.T) {
	parts := []string{"Hello ", "из облака ", "по токенам"}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/v1/chat/completions" {
			t.Fatalf("unexpected upstream request: %s %s", r.Method, r.URL.Path)
		}
		if r.Header.Get("X-Internal-Gateway-Secret") != "stream-test-secret" {
			t.Fatal("internal gateway secret header missing")
		}
		var request struct {
			Stream bool `json:"stream"`
			Model  string `json:"model"`
		}
		if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
			t.Fatalf("decode upstream request: %v", err)
		}
		if !request.Stream || request.Model != "auto" {
			t.Fatalf("expected stream=true and model=auto, got %+v", request)
		}

		w.Header().Set("Content-Type", "text/event-stream")
		flusher, ok := w.(http.Flusher)
		if !ok {
			t.Fatal("test server does not support flushing")
		}
		for _, part := range parts {
			frame, _ := json.Marshal(map[string]any{
				"id": "chatcmpl-stream-test",
				"model": "test-model",
				"choices": []map[string]any{{
					"index": 0,
					"delta": map[string]any{"content": part},
					"finish_reason": nil,
				}},
			})
			_, _ = fmt.Fprintf(w, "data: %s\n\n", frame)
			flusher.Flush()
		}
		finalFrame, _ := json.Marshal(map[string]any{
			"id": "chatcmpl-stream-test",
			"model": "test-model",
			"choices": []map[string]any{{"index": 0, "delta": map[string]any{}, "finish_reason": "stop"}},
			"usage": map[string]any{"prompt_tokens": 12, "completion_tokens": 8},
			"_versus_meta": map[string]any{"provider": "test-provider"},
		})
		_, _ = fmt.Fprintf(w, "data: %s\n\n", finalFrame)
		_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer server.Close()

	client := NewClient(server.URL, "stream-test-secret", 5*time.Second)
	var received []string
	result, err := client.ChatCompletionStream(context.Background(), &versusv1.ChatCompletionRequest{
		Model: "auto",
		Messages: []*versusv1.ChatMessage{{Role: "user", Content: "test"}},
	}, func(delta string) error {
		received = append(received, delta)
		return nil
	})
	if err != nil {
		t.Fatalf("ChatCompletionStream returned error: %v", err)
	}
	if !reflect.DeepEqual(received, parts) {
		t.Fatalf("unexpected streamed deltas: got %#v want %#v", received, parts)
	}
	if result.Content != "Hello из облака по токенам" {
		t.Fatalf("unexpected assembled content: %q", result.Content)
	}
	if result.ID != "chatcmpl-stream-test" || result.Model != "test-model" || result.ProviderSlug != "test-provider" {
		t.Fatalf("unexpected completion metadata: %+v", result)
	}
	if result.PromptTokens != 12 || result.CompletionTokens != 8 || result.FinishReason != "stop" {
		t.Fatalf("unexpected usage/finish metadata: %+v", result)
	}
}
