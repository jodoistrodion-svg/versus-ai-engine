package search

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

func TestSearXNGJSONParsingAndCascadeFailover(t *testing.T) {
	searxSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("safesearch") != "0" || r.URL.Query().Get("format") != "json" {
			t.Fatalf("unexpected SearXNG query params: %s", r.URL.RawQuery)
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"results": []map[string]any{
				{
					"title":   "Versus Test Hit 1",
					"url":     "https://example.org/doc/",
					"content": "First result snippet",
					"engine":  "google",
				},
				{
					"title":   "Duplicate Normalized Hit",
					"url":     "https://example.org/doc",
					"content": "Duplicate should be deduped",
					"engine":  "bing",
				},
				{
					"title":   "Versus Test Hit 2",
					"url":     "https://github.com/grpc/grpc-go",
					"content": "Second distinct hit",
					"engine":  "github",
				},
			},
		})
	}))
	defer searxSrv.Close()

	s := NewSearcher(searxSrv.URL)
	resp, err := s.Search(context.Background(), &versusv1.WebSearchRequest{
		Query:      "grpc-go",
		MaxResults: 5,
	})
	if err != nil {
		t.Fatalf("SearXNG Search failed: %v", err)
	}
	if resp.GetProviderUsed() != "searxng" {
		t.Fatalf("expected provider searxng, got %q", resp.GetProviderUsed())
	}
	if len(resp.GetResults()) != 2 {
		t.Fatalf("expected 2 deduplicated results, got %d", len(resp.GetResults()))
	}

	// Simulate SearXNG 503 failure -> cascade falls back to fallback HTML server.
	failSearx := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "upstream unavailable", http.StatusServiceUnavailable)
	}))
	defer failSearx.Close()

	ddgSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html")
		_, _ = w.Write([]byte(`<html><body>
			<div class="result">
				<a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fgo.dev%2Fdoc%2F">Go Documentation</a>
				<a class="result__snippet">Official Go language docs.</a>
			</div>
		</body></html>`))
	}))
	defer ddgSrv.Close()

	fallbackSearcher := NewSearcher(failSearx.URL)
	fallbackSearcher.SetFallbackURLsForTest(ddgSrv.URL, "", "")
	fbResp, err := fallbackSearcher.Search(context.Background(), &versusv1.WebSearchRequest{
		Query:      "go doc",
		MaxResults: 3,
	})
	if err != nil {
		t.Fatalf("fallback Search failed: %v", err)
	}
	if fbResp.GetProviderUsed() != "duckduckgo_html" {
		t.Fatalf("expected failover to duckduckgo_html, got %q", fbResp.GetProviderUsed())
	}
	if len(fbResp.GetResults()) != 1 || fbResp.GetResults()[0].GetUrl() != "https://go.dev/doc/" {
		t.Fatalf("unexpected fallback result: %+v", fbResp.GetResults())
	}
}

func TestLiveCascadingWebSearch(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()

	// Closed loopback SearXNG port forces live fallback cascade to public search engines.
	s := NewSearcher("http://127.0.0.1:1")
	resp, err := s.Search(ctx, &versusv1.WebSearchRequest{
		Query:      "golang grpc protocol buffers",
		MaxResults: 5,
	})
	if err != nil {
		t.Fatalf("live cascading search failed: %v", err)
	}
	if resp.GetProviderUsed() == "" || resp.GetProviderUsed() == "searxng" {
		t.Fatalf("expected live fallback provider, got %q", resp.GetProviderUsed())
	}
	if len(resp.GetResults()) == 0 {
		t.Fatalf("expected non-empty live search results")
	}
	for _, r := range resp.GetResults() {
		if !strings.HasPrefix(r.GetUrl(), "http") || strings.TrimSpace(r.GetTitle()) == "" {
			t.Fatalf("invalid live search hit: %+v", r)
		}
	}
}
