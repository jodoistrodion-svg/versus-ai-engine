package rag

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
)

const (
	DefaultEmbedDim       = 768
	DefaultEmbedBatchSize = 32
)

type Embedder interface {
	EmbedBatch(ctx context.Context, texts []string) (model string, vectors [][]float32, err error)
}

// LiveSemanticEmbedder queries real neural embedding providers:
// 1) Configured VERSUS_EMBEDDINGS_URL (Cloud Gateway / Python Federation /v1/embeddings)
// 2) Google Gemini native gemini-embedding-001 (outputDimensionality: 768)
// 3) OpenRouter openai/text-embedding-3-small (dimensions: 768)
type LiveSemanticEmbedder struct {
	vault      *secrets.Vault
	httpClient *http.Client
	dim        int
}

func NewLiveSemanticEmbedder(vault *secrets.Vault) *LiveSemanticEmbedder {
	return &LiveSemanticEmbedder{
		vault: vault,
		httpClient: &http.Client{
			Timeout: 30 * time.Second,
		},
		dim: DefaultEmbedDim,
	}
}

func (e *LiveSemanticEmbedder) EmbedBatch(ctx context.Context, texts []string) (string, [][]float32, error) {
	if len(texts) == 0 {
		return "", nil, nil
	}

	var usedModel string
	allVecs := make([][]float32, 0, len(texts))

	for start := 0; start < len(texts); start += DefaultEmbedBatchSize {
		end := start + DefaultEmbedBatchSize
		if end > len(texts) {
			end = len(texts)
		}
		batch := texts[start:end]
		model, vecs, err := e.embedSingleBatch(ctx, batch)
		if err != nil {
			return "", nil, err
		}
		if len(vecs) != len(batch) {
			return "", nil, fmt.Errorf("embedding count mismatch: expected %d, got %d", len(batch), len(vecs))
		}
		usedModel = model
		allVecs = append(allVecs, vecs...)
	}

	return usedModel, allVecs, nil
}

func (e *LiveSemanticEmbedder) embedSingleBatch(ctx context.Context, texts []string) (string, [][]float32, error) {
	var errs []string

	// Strategy 1: Local or Cloud Gateway /v1/embeddings endpoint
	if embURL := strings.TrimSpace(os.Getenv("VERSUS_EMBEDDINGS_URL")); embURL != "" {
		model, vecs, err := e.callOpenAICompat(ctx, embURL, "", "auto", texts)
		if err == nil {
			return model, vecs, nil
		}
		errs = append(errs, fmt.Sprintf("endpoint(%s): %v", embURL, err))
	}

	// Strategy 2: Google Gemini gemini-embedding-001
	if gKey := e.resolveCredential(ctx, "GEMINI_API_KEY", "google_ai_studio", "gemini_api_key"); gKey != "" {
		vecs, err := e.callGeminiBatch(ctx, gKey, texts)
		if err == nil {
			return "gemini-embedding-001", vecs, nil
		}
		errs = append(errs, fmt.Sprintf("gemini-embedding-001: %v", err))
	}

	// Strategy 3: OpenRouter openai/text-embedding-3-small
	if orKey := e.resolveCredential(ctx, "OPENROUTER_API_KEY", "openrouter", "openrouter_api_key"); orKey != "" {
		model, vecs, err := e.callOpenAICompat(ctx, "https://openrouter.ai/api/v1/embeddings", orKey, "openai/text-embedding-3-small", texts)
		if err == nil {
			return model, vecs, nil
		}
		errs = append(errs, fmt.Sprintf("openrouter: %v", err))
	}

	if len(errs) == 0 {
		return "", nil, errors.New("no live semantic embedding credentials or endpoint configured (set VERSUS_EMBEDDINGS_URL, GEMINI_API_KEY, or OPENROUTER_API_KEY)")
	}
	return "", nil, fmt.Errorf("all semantic embedding providers failed: %s", strings.Join(errs, "; "))
}

func (e *LiveSemanticEmbedder) callGeminiBatch(ctx context.Context, apiKey string, texts []string) ([][]float32, error) {
	type part struct {
		Text string `json:"text"`
	}
	type content struct {
		Parts []part `json:"parts"`
	}
	type reqItem struct {
		Model                string  `json:"model"`
		Content              content `json:"content"`
		OutputDimensionality int     `json:"outputDimensionality"`
	}
	items := make([]reqItem, len(texts))
	for i, t := range texts {
		items[i] = reqItem{
			Model:                "models/gemini-embedding-001",
			Content:              content{Parts: []part{{Text: t}}},
			OutputDimensionality: e.dim,
		}
	}

	rawBody, err := json.Marshal(map[string]any{"requests": items})
	if err != nil {
		return nil, err
	}
	url := fmt.Sprintf("https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:batchEmbedContents?key=%s", apiKey)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(rawBody))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := e.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}

	var parsed struct {
		Embeddings []struct {
			Values []float32 `json:"values"`
		} `json:"embeddings"`
	}
	if err := json.Unmarshal(respBytes, &parsed); err != nil {
		return nil, err
	}
	if len(parsed.Embeddings) != len(texts) {
		return nil, fmt.Errorf("expected %d embeddings, got %d", len(texts), len(parsed.Embeddings))
	}

	out := make([][]float32, len(parsed.Embeddings))
	for i, emb := range parsed.Embeddings {
		if len(emb.Values) == 0 {
			return nil, fmt.Errorf("empty vector at index %d", i)
		}
		out[i] = normalizeL2(emb.Values)
	}
	return out, nil
}

func (e *LiveSemanticEmbedder) callOpenAICompat(ctx context.Context, url, bearerKey, model string, texts []string) (string, [][]float32, error) {
	payload := map[string]any{
		"model":      model,
		"input":      texts,
		"dimensions": e.dim,
	}
	rawBody, err := json.Marshal(payload)
	if err != nil {
		return "", nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(rawBody))
	if err != nil {
		return "", nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	if bearerKey != "" {
		req.Header.Set("Authorization", "Bearer "+bearerKey)
	}

	resp, err := e.httpClient.Do(req)
	if err != nil {
		return "", nil, err
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	if err != nil {
		return "", nil, err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return "", nil, fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}

	var parsed struct {
		Model string `json:"model"`
		Data  []struct {
			Index     int       `json:"index"`
			Embedding []float32 `json:"embedding"`
		} `json:"data"`
	}
	if err := json.Unmarshal(respBytes, &parsed); err != nil {
		return "", nil, err
	}
	if len(parsed.Data) != len(texts) {
		return "", nil, fmt.Errorf("expected %d embeddings, got %d", len(texts), len(parsed.Data))
	}

	out := make([][]float32, len(texts))
	for _, item := range parsed.Data {
		if item.Index < 0 || item.Index >= len(texts) || len(item.Embedding) == 0 {
			return "", nil, fmt.Errorf("invalid embedding item index %d", item.Index)
		}
		out[item.Index] = normalizeL2(item.Embedding)
	}
	usedModel := strings.TrimSpace(parsed.Model)
	if usedModel == "" {
		usedModel = model
	}
	return usedModel, out, nil
}

func (e *LiveSemanticEmbedder) resolveCredential(ctx context.Context, envName string, vaultKeys ...string) string {
	if val := strings.TrimSpace(os.Getenv(envName)); val != "" {
		return val
	}
	if e.vault != nil {
		for _, k := range vaultKeys {
			if raw, _, found, err := e.vault.Get(ctx, "providers", k); err == nil && found {
				if trimmed := strings.TrimSpace(string(raw)); trimmed != "" {
					return trimmed
				}
			}
		}
	}
	return findDotEnvKey(envName)
}

func findDotEnvKey(keyName string) string {
	var candidates []string
	if custom := strings.TrimSpace(os.Getenv("VERSUS_DOTENV_PATH")); custom != "" {
		candidates = append(candidates, custom)
	}
	if cwd, err := os.Getwd(); err == nil {
		cur := cwd
		for i := 0; i < 8; i++ {
			candidates = append(candidates, filepath.Join(cur, ".env"))
			parent := filepath.Dir(cur)
			if parent == cur {
				break
			}
			cur = parent
		}
	}
	if exe, err := os.Executable(); err == nil {
		cur := filepath.Dir(exe)
		for i := 0; i < 6; i++ {
			candidates = append(candidates, filepath.Join(cur, ".env"))
			parent := filepath.Dir(cur)
			if parent == cur {
				break
			}
			cur = parent
		}
	}

	for _, envPath := range candidates {
		f, err := os.Open(envPath)
		if err != nil {
			continue
		}
		sc := bufio.NewScanner(f)
		for sc.Scan() {
			line := strings.TrimSpace(sc.Text())
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			eq := strings.IndexByte(line, '=')
			if eq <= 0 {
				continue
			}
			k := strings.TrimSpace(line[:eq])
			if k == keyName {
				v := strings.TrimSpace(line[eq+1:])
				v = strings.Trim(v, `"'`)
				_ = f.Close()
				if v != "" {
					return v
				}
			}
		}
		_ = f.Close()
	}
	return ""
}

func normalizeL2(v []float32) []float32 {
	out := make([]float32, len(v))
	var sumSq float64
	for _, x := range v {
		sumSq += float64(x) * float64(x)
	}
	if sumSq <= 0 {
		copy(out, v)
		return out
	}
	inv := float32(1.0 / math.Sqrt(sumSq))
	for i, x := range v {
		out[i] = x * inv
	}
	return out
}

func EncodeVector(v []float32) []byte {
	buf := make([]byte, len(v)*4)
	for i, x := range v {
		binary.LittleEndian.PutUint32(buf[i*4:], math.Float32bits(x))
	}
	return buf
}

func DecodeVector(b []byte) []float32 {
	if len(b) == 0 || len(b)%4 != 0 {
		return nil
	}
	n := len(b) / 4
	out := make([]float32, n)
	for i := 0; i < n; i++ {
		out[i] = math.Float32frombits(binary.LittleEndian.Uint32(b[i*4:]))
	}
	return out
}

func CosineSimilarity(a, b []float32) float64 {
	if len(a) == 0 || len(a) != len(b) {
		return 0
	}
	var dot, normA, normB float64
	for i := range a {
		fa, fb := float64(a[i]), float64(b[i])
		dot += fa * fb
		normA += fa * fa
		normB += fb * fb
	}
	if normA <= 0 || normB <= 0 {
		return 0
	}
	return dot / (math.Sqrt(normA) * math.Sqrt(normB))
}
