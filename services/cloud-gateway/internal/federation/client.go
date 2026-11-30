package federation

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

// Client communicates exclusively with the internal localhost Python LLM Federation service
// (versus_ai_engine: providers_registry, delegator, circuit_breaker, vault).
type Client struct {
	baseURL        string
	internalSecret string
	httpClient     *http.Client
}

func NewClient(baseURL, internalSecret string, timeout time.Duration) *Client {
	if timeout <= 0 {
		timeout = 60 * time.Second
	}
	return &Client{
		baseURL:        strings.TrimRight(baseURL, "/"),
		internalSecret: internalSecret,
		httpClient: &http.Client{
			Timeout: timeout,
		},
	}
}

type HealthStatus struct {
	Status         string  `json:"status"`
	Timestamp      float64 `json:"timestamp"`
	TotalProviders int     `json:"total_providers"`
	ActiveKeys     int     `json:"active_keys"`
}

func (c *Client) Health(ctx context.Context) (*HealthStatus, error) {
	var resp HealthStatus
	if err := c.doJSON(ctx, http.MethodGet, "/health", nil, &resp); err != nil {
		return nil, err
	}
	return &resp, nil
}

type rawProvider struct {
	ID           int32  `json:"id"`
	Slug         string `json:"slug"`
	Name         string `json:"name"`
	Tier         string `json:"tier"`
	Protocol     string `json:"protocol"`
	DefaultModel string `json:"default_model"`
	HasKey       bool   `json:"has_key"`
	CircuitState string `json:"circuit_state"`
}

type rawCircuitStatus struct {
	State     string `json:"state"`
	Failures  int32  `json:"failures"`
	Successes int32  `json:"successes"`
}

func (c *Client) ListProviders(ctx context.Context) ([]*versusv1.ProviderSummary, error) {
	var providers []rawProvider
	if err := c.doJSON(ctx, http.MethodGet, "/providers", nil, &providers); err != nil {
		return nil, err
	}

	circuits := make(map[string]rawCircuitStatus)
	_ = c.doJSON(ctx, http.MethodGet, "/circuit/status", nil, &circuits)

	out := make([]*versusv1.ProviderSummary, 0, len(providers))
	for _, p := range providers {
		state := p.CircuitState
		var failures, successes int32
		if cs, ok := circuits[p.Slug]; ok {
			if cs.State != "" {
				state = cs.State
			}
			failures = cs.Failures
			successes = cs.Successes
		}
		out = append(out, &versusv1.ProviderSummary{
			Id:           p.ID,
			Slug:         p.Slug,
			Name:         p.Name,
			Tier:         p.Tier,
			Protocol:     p.Protocol,
			DefaultModel: p.DefaultModel,
			HasKey:       p.HasKey,
			CircuitState: state,
			Failures:     failures,
			Successes:    successes,
		})
	}
	return out, nil
}

type rawModelsResponse struct {
	Object string `json:"object"`
	Data   []struct {
		ID      string `json:"id"`
		Object  string `json:"object"`
		OwnedBy string `json:"owned_by"`
	} `json:"data"`
}

func (c *Client) ListModels(ctx context.Context) ([]*versusv1.ModelDescriptor, error) {
	var raw rawModelsResponse
	if err := c.doJSON(ctx, http.MethodGet, "/v1/models", nil, &raw); err != nil {
		return nil, err
	}
	out := make([]*versusv1.ModelDescriptor, 0, len(raw.Data))
	for _, m := range raw.Data {
		out = append(out, &versusv1.ModelDescriptor{
			Id:      m.ID,
			OwnedBy: m.OwnedBy,
			Object:  m.Object,
		})
	}
	return out, nil
}

type CompletionResult struct {
	ID               string
	Model            string
	ProviderSlug     string
	Content          string
	FinishReason     string
	PromptTokens     int32
	CompletionTokens int32
	RawPayload       json.RawMessage
}

type upstreamChatRequest struct {
	Model       string            `json:"model"`
	Messages    []upstreamMessage `json:"messages"`
	Temperature float64           `json:"temperature,omitempty"`
	MaxTokens   int32             `json:"max_tokens,omitempty"`
	ClientEnv   string            `json:"client_env,omitempty"`
	Stream      bool              `json:"stream,omitempty"`
}

type upstreamMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type upstreamChatResponse struct {
	ID      string `json:"id"`
	Model   string `json:"model"`
	Choices []struct {
		Message struct {
			Role    string `json:"role"`
			Content string `json:"content"`
		} `json:"message"`
		FinishReason string `json:"finish_reason"`
	} `json:"choices"`
	Usage struct {
		PromptTokens     int32 `json:"prompt_tokens"`
		CompletionTokens int32 `json:"completion_tokens"`
	} `json:"usage"`
	VersusMeta struct {
		Provider string `json:"provider"`
	} `json:"_versus_meta"`
}

func buildUpstreamChatRequest(req *versusv1.ChatCompletionRequest) upstreamChatRequest {
	msgs := make([]upstreamMessage, 0, len(req.GetMessages())+1)

	// Automatically inject grounded local RAG chunks when provided by the Local Agent / Desktop shell.
	if chunks := req.GetRagContext(); len(chunks) > 0 {
		var b strings.Builder
		b.WriteString("[LOCAL WORKSPACE RAG CONTEXT]\\n")
		for _, ch := range chunks {
			fmt.Fprintf(&b, "--- %s:%d-%d (score=%.3f) ---\\n%s\\n",
				ch.GetFilePath(), ch.GetStartLine(), ch.GetEndLine(), ch.GetScore(), ch.GetContent())
		}
		msgs = append(msgs, upstreamMessage{Role: "system", Content: b.String()})
	}

	for _, m := range req.GetMessages() {
		msgs = append(msgs, upstreamMessage{Role: m.GetRole(), Content: m.GetContent()})
	}

	model := strings.TrimSpace(req.GetModel())
	if model == "" {
		model = "auto"
	}
	clientEnv := strings.TrimSpace(req.GetClientEnv())
	if clientEnv == "" {
		clientEnv = "desktop"
	}

	return upstreamChatRequest{
		Model:       model,
		Messages:    msgs,
		Temperature: req.GetTemperature(),
		MaxTokens:   req.GetMaxTokens(),
		ClientEnv:   clientEnv,
	}
}

func (c *Client) ChatCompletion(ctx context.Context, req *versusv1.ChatCompletionRequest) (*CompletionResult, error) {
	payload := buildUpstreamChatRequest(req)
	rawBytes, err := c.doRaw(ctx, http.MethodPost, "/v1/chat/completions", payload)
	if err != nil {
		return nil, err
	}

	var parsed upstreamChatResponse
	if err := json.Unmarshal(rawBytes, &parsed); err != nil {
		return nil, fmt.Errorf("decode federation chat completion: %w", err)
	}

	content := ""
	finishReason := "stop"
	if len(parsed.Choices) > 0 {
		content = parsed.Choices[0].Message.Content
		if parsed.Choices[0].FinishReason != "" {
			finishReason = parsed.Choices[0].FinishReason
		}
	}

	return &CompletionResult{
		ID:               parsed.ID,
		Model:            parsed.Model,
		ProviderSlug:     parsed.VersusMeta.Provider,
		Content:          content,
		FinishReason:     finishReason,
		PromptTokens:     parsed.Usage.PromptTokens,
		CompletionTokens: parsed.Usage.CompletionTokens,
		RawPayload:       rawBytes,
	}, nil
}

func (c *Client) ChatCompletionStream(
	ctx context.Context,
	req *versusv1.ChatCompletionRequest,
	onDelta func(string) error,
) (*CompletionResult, error) {
	payload := buildUpstreamChatRequest(req)
	payload.Stream = true
	body, err := json.Marshal(payload)
	if err != nil {
		return nil, fmt.Errorf("marshal streaming chat request: %w", err)
	}

	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+"/v1/chat/completions", bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("create streaming federation request: %w", err)
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Accept", "text/event-stream")
	if c.internalSecret != "" {
		httpReq.Header.Set("X-Internal-Gateway-Secret", c.internalSecret)
	}

	resp, err := c.httpClient.Do(httpReq)
	if err != nil {
		return nil, fmt.Errorf("federation streaming chat completion: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		bodyBytes, readErr := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
		if readErr != nil {
			return nil, fmt.Errorf("federation stream returned HTTP %d (read body: %w)", resp.StatusCode, readErr)
		}
		return nil, fmt.Errorf("federation stream returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(bodyBytes)))
	}

	result := &CompletionResult{Model: payload.Model, FinishReason: "stop"}
	var content strings.Builder
	sawDone := false
	scanner := bufio.NewScanner(resp.Body)
	scanner.Buffer(make([]byte, 64*1024), 4<<20)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if !strings.HasPrefix(line, "data:") {
			continue
		}
		data := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if data == "" {
			continue
		}
		if data == "[DONE]" {
			sawDone = true
			break
		}

		var frame struct {
			ID      string `json:"id"`
			Model   string `json:"model"`
			Choices []struct {
				Delta struct {
					Content  string `json:"content"`
					Reasoning string `json:"reasoning"`
				} `json:"delta"`
				FinishReason string `json:"finish_reason"`
			} `json:"choices"`
			Usage struct {
				PromptTokens     int32 `json:"prompt_tokens"`
				CompletionTokens int32 `json:"completion_tokens"`
			} `json:"usage"`
			VersusMeta struct {
				Provider string `json:"provider"`
			} `json:"_versus_meta"`
			Error json.RawMessage `json:"error"`
		}
		if err := json.Unmarshal([]byte(data), &frame); err != nil {
			return nil, fmt.Errorf("decode federation SSE frame: %w", err)
		}
		if len(frame.Error) > 0 && string(frame.Error) != "null" {
			return nil, fmt.Errorf("federation stream error: %s", string(frame.Error))
		}
		if frame.ID != "" {
			result.ID = frame.ID
		}
		if frame.Model != "" {
			result.Model = frame.Model
		}
		if frame.VersusMeta.Provider != "" {
			result.ProviderSlug = frame.VersusMeta.Provider
		}
		result.PromptTokens = frame.Usage.PromptTokens
		result.CompletionTokens = frame.Usage.CompletionTokens
		if len(frame.Choices) > 0 {
			choice := frame.Choices[0]
			if choice.FinishReason != "" {
				result.FinishReason = choice.FinishReason
			}
			delta := choice.Delta.Content
			if delta == "" {
				delta = choice.Delta.Reasoning
			}
			if delta != "" {
				content.WriteString(delta)
				if onDelta != nil {
					if err := onDelta(delta); err != nil {
						return nil, fmt.Errorf("forward chat delta to gRPC client: %w", err)
					}
				}
			}
		}
	}
	if err := scanner.Err(); err != nil {
		return nil, fmt.Errorf("read federation SSE stream: %w", err)
	}
	if !sawDone {
		return nil, fmt.Errorf("federation SSE stream ended before [DONE]")
	}
	result.Content = content.String()
	if result.ID == "" {
		result.ID = fmt.Sprintf("chatcmpl-versus-%d", time.Now().UnixNano())
	}
	return result, nil
}

type EmbeddingsResult struct {
	Object string `json:"object"`
	Model  string `json:"model"`
	Data   []struct {
		Object    string    `json:"object"`
		Index     int       `json:"index"`
		Embedding []float32 `json:"embedding"`
	} `json:"data"`
	RawPayload json.RawMessage `json:"-"`
}

func (c *Client) Embeddings(ctx context.Context, inputs []string, model string, dimensions int) (*EmbeddingsResult, error) {
	if len(inputs) == 0 {
		return nil, fmt.Errorf("inputs must not be empty")
	}
	if model == "" {
		model = "auto"
	}
	if dimensions <= 0 {
		dimensions = 768
	}
	payload := map[string]any{
		"input":      inputs,
		"model":      model,
		"dimensions": dimensions,
	}
	rawBytes, err := c.doRaw(ctx, http.MethodPost, "/v1/embeddings", payload)
	if err != nil {
		return nil, err
	}
	var parsed EmbeddingsResult
	if err := json.Unmarshal(rawBytes, &parsed); err != nil {
		return nil, fmt.Errorf("decode federation embeddings: %w", err)
	}
	parsed.RawPayload = rawBytes
	return &parsed, nil
}

func (c *Client) doJSON(ctx context.Context, method, path string, reqBody any, out any) error {
	raw, err := c.doRaw(ctx, method, path, reqBody)
	if err != nil {
		return err
	}
	if out == nil {
		return nil
	}
	if err := json.Unmarshal(raw, out); err != nil {
		return fmt.Errorf("decode %s %s response: %w", method, path, err)
	}
	return nil
}

func (c *Client) doRaw(ctx context.Context, method, path string, reqBody any) ([]byte, error) {
	var bodyReader io.Reader
	if reqBody != nil {
		b, err := json.Marshal(reqBody)
		if err != nil {
			return nil, fmt.Errorf("marshal request: %w", err)
		}
		bodyReader = bytes.NewReader(b)
	}

	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, bodyReader)
	if err != nil {
		return nil, fmt.Errorf("create request: %w", err)
	}
	if reqBody != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if c.internalSecret != "" {
		req.Header.Set("X-Internal-Gateway-Secret", c.internalSecret)
	}

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("federation %s %s: %w", method, path, err)
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return nil, fmt.Errorf("read federation response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("federation %s %s returned HTTP %d: %s", method, path, resp.StatusCode, strings.TrimSpace(string(body)))
	}
	return body, nil
}
