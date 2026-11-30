package websearch

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	xhtml "golang.org/x/net/html"
)

const (
	DefaultMaxResults  = 8
	MaxAllowedResults  = 25
	defaultBrowserUA   = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
	defaultWikipediaUA = "VersusAI-Gateway/3.0 (+https://versus.ai)"
)

var htmlTagRe = regexp.MustCompile(`<[^>]+>`)

// Searcher executes unrestricted cascading web searches across SearXNG and live public search fallbacks.
type Searcher struct {
	searxngURL string
	httpClient *http.Client

	ddgHTMLURL   string
	ddgLiteURL   string
	wikipediaURL string
}

func NewSearcher(searxngURL string) *Searcher {
	return &Searcher{
		searxngURL: strings.TrimRight(strings.TrimSpace(searxngURL), "/"),
		httpClient: &http.Client{
			Timeout: 6 * time.Second,
		},
		ddgHTMLURL:   "https://html.duckduckgo.com/html/",
		ddgLiteURL:   "https://lite.duckduckgo.com/lite/",
		wikipediaURL: "https://en.wikipedia.org/w/api.php",
	}
}

func (s *Searcher) SetFallbackURLsForTest(ddgHTML, ddgLite, wiki string) {
	if ddgHTML != "" {
		s.ddgHTMLURL = ddgHTML
	}
	if ddgLite != "" {
		s.ddgLiteURL = ddgLite
	}
	if wiki != "" {
		s.wikipediaURL = wiki
	}
}

// Search queries configured providers in cascading order with zero artificial content filtering.
func (s *Searcher) Search(ctx context.Context, req *versusv1.WebSearchRequest) (*versusv1.WebSearchResponse, error) {
	started := time.Now()
	q := strings.TrimSpace(req.GetQuery())
	if q == "" {
		return nil, errors.New("query must not be empty")
	}
	maxResults := int(req.GetMaxResults())
	if maxResults <= 0 {
		maxResults = DefaultMaxResults
	}
	if maxResults > MaxAllowedResults {
		maxResults = MaxAllowedResults
	}
	lang := strings.TrimSpace(req.GetLanguage())

	var errs []string

	if s.searxngURL != "" {
		results, err := s.searchSearXNG(ctx, q, maxResults, req.GetEngines(), lang)
		if err == nil && len(results) > 0 {
			return &versusv1.WebSearchResponse{
				Query:        q,
				ProviderUsed: "searxng",
				Results:      dedupeAndCap(results, maxResults),
				DurationMs:   time.Since(started).Milliseconds(),
			}, nil
		}
		if err != nil {
			errs = append(errs, "searxng: "+err.Error())
		} else {
			errs = append(errs, "searxng: empty results")
		}
	}

	if results, err := s.searchDuckDuckGoHTML(ctx, q, maxResults); err == nil && len(results) > 0 {
		return &versusv1.WebSearchResponse{
			Query:        q,
			ProviderUsed: "duckduckgo_html",
			Results:      dedupeAndCap(results, maxResults),
			DurationMs:   time.Since(started).Milliseconds(),
		}, nil
	} else if err != nil {
		errs = append(errs, "duckduckgo_html: "+err.Error())
	} else {
		errs = append(errs, "duckduckgo_html: empty results")
	}

	if results, err := s.searchDuckDuckGoLite(ctx, q, maxResults); err == nil && len(results) > 0 {
		return &versusv1.WebSearchResponse{
			Query:        q,
			ProviderUsed: "duckduckgo_lite",
			Results:      dedupeAndCap(results, maxResults),
			DurationMs:   time.Since(started).Milliseconds(),
		}, nil
	} else if err != nil {
		errs = append(errs, "duckduckgo_lite: "+err.Error())
	} else {
		errs = append(errs, "duckduckgo_lite: empty results")
	}

	if results, err := s.searchWikipedia(ctx, q, maxResults); err == nil && len(results) > 0 {
		return &versusv1.WebSearchResponse{
			Query:        q,
			ProviderUsed: "wikipedia_api",
			Results:      dedupeAndCap(results, maxResults),
			DurationMs:   time.Since(started).Milliseconds(),
		}, nil
	} else if err != nil {
		errs = append(errs, "wikipedia_api: "+err.Error())
	} else {
		errs = append(errs, "wikipedia_api: empty results")
	}

	return nil, fmt.Errorf("all web search providers failed (%s)", strings.Join(errs, "; "))
}

func (s *Searcher) searchSearXNG(ctx context.Context, query string, maxResults int, engines []string, language string) ([]*versusv1.WebSearchResult, error) {
	u, err := url.Parse(s.searxngURL + "/search")
	if err != nil {
		return nil, err
	}
	qp := u.Query()
	qp.Set("q", query)
	qp.Set("format", "json")
	qp.Set("safesearch", "0")
	if language != "" {
		qp.Set("language", language)
	}
	if len(engines) > 0 {
		qp.Set("engines", strings.Join(engines, ","))
	}
	u.RawQuery = qp.Encode()

	callCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	req, err := http.NewRequestWithContext(callCtx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", defaultWikipediaUA)

	resp, err := s.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		body, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return nil, fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(body)))
	}

	var parsed struct {
		Results []struct {
			Title         string `json:"title"`
			URL           string `json:"url"`
			Content       string `json:"content"`
			Engine        string `json:"engine"`
			PublishedDate string `json:"publishedDate"`
		} `json:"results"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 2<<20)).Decode(&parsed); err != nil {
		return nil, err
	}

	out := make([]*versusv1.WebSearchResult, 0, len(parsed.Results))
	for _, item := range parsed.Results {
		targetURL := strings.TrimSpace(item.URL)
		if targetURL == "" {
			continue
		}
		eng := strings.TrimSpace(item.Engine)
		if eng == "" {
			eng = "searxng"
		}
		out = append(out, &versusv1.WebSearchResult{
			Title:       strings.TrimSpace(item.Title),
			Url:         targetURL,
			Snippet:     strings.TrimSpace(item.Content),
			Engine:      eng,
			PublishedAt: strings.TrimSpace(item.PublishedDate),
		})
		if len(out) >= maxResults*2 {
			break
		}
	}
	return out, nil
}

func (s *Searcher) searchDuckDuckGoHTML(ctx context.Context, query string, maxResults int) ([]*versusv1.WebSearchResult, error) {
	form := url.Values{}
	form.Set("q", query)
	form.Set("kp", "-2")

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, s.ddgHTMLURL, strings.NewReader(form.Encode()))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("User-Agent", defaultBrowserUA)

	resp, err := s.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	doc, err := xhtml.Parse(io.LimitReader(resp.Body, 2<<20))
	if err != nil {
		return nil, err
	}

	type hit struct {
		title   string
		url     string
		snippet string
	}
	var hits []hit
	var cur *hit

	var walk func(*xhtml.Node)
	walk = func(n *xhtml.Node) {
		if n.Type == xhtml.ElementNode {
			cls := getAttr(n, "class")
			if n.Data == "a" && hasClass(cls, "result__a") {
				href := unwrapDDGURL(getAttr(n, "href"))
				title := cleanWhitespace(nodeText(n))
				if href != "" && title != "" {
					hits = append(hits, hit{title: title, url: href})
					cur = &hits[len(hits)-1]
				}
			} else if cur != nil && hasClass(cls, "result__snippet") && cur.snippet == "" {
				cur.snippet = cleanWhitespace(nodeText(n))
			}
		}
		for c := n.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(doc)

	out := make([]*versusv1.WebSearchResult, 0, len(hits))
	for _, h := range hits {
		out = append(out, &versusv1.WebSearchResult{
			Title:   h.title,
			Url:     h.url,
			Snippet: h.snippet,
			Engine:  "duckduckgo",
		})
		if len(out) >= maxResults*2 {
			break
		}
	}
	return out, nil
}

func (s *Searcher) searchDuckDuckGoLite(ctx context.Context, query string, maxResults int) ([]*versusv1.WebSearchResult, error) {
	form := url.Values{}
	form.Set("q", query)
	form.Set("kp", "-2")

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, s.ddgLiteURL, strings.NewReader(form.Encode()))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("User-Agent", defaultBrowserUA)

	resp, err := s.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	doc, err := xhtml.Parse(io.LimitReader(resp.Body, 2<<20))
	if err != nil {
		return nil, err
	}

	type hit struct {
		title   string
		url     string
		snippet string
	}
	var hits []hit
	var cur *hit

	var walk func(*xhtml.Node)
	walk = func(n *xhtml.Node) {
		if n.Type == xhtml.ElementNode {
			cls := getAttr(n, "class")
			if n.Data == "a" && hasClass(cls, "result-link") {
				href := unwrapDDGURL(getAttr(n, "href"))
				title := cleanWhitespace(nodeText(n))
				if href != "" && title != "" {
					hits = append(hits, hit{title: title, url: href})
					cur = &hits[len(hits)-1]
				}
			} else if cur != nil && hasClass(cls, "result-snippet") && cur.snippet == "" {
				cur.snippet = cleanWhitespace(nodeText(n))
			}
		}
		for c := n.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(doc)

	out := make([]*versusv1.WebSearchResult, 0, len(hits))
	for _, h := range hits {
		out = append(out, &versusv1.WebSearchResult{
			Title:   h.title,
			Url:     h.url,
			Snippet: h.snippet,
			Engine:  "duckduckgo",
		})
		if len(out) >= maxResults*2 {
			break
		}
	}
	return out, nil
}

func (s *Searcher) searchWikipedia(ctx context.Context, query string, maxResults int) ([]*versusv1.WebSearchResult, error) {
	u, err := url.Parse(s.wikipediaURL)
	if err != nil {
		return nil, err
	}
	qp := u.Query()
	qp.Set("action", "query")
	qp.Set("list", "search")
	qp.Set("format", "json")
	qp.Set("utf8", "1")
	qp.Set("srlimit", strconv.Itoa(maxResults))
	qp.Set("srsearch", query)
	u.RawQuery = qp.Encode()

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", defaultWikipediaUA)

	resp, err := s.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	var parsed struct {
		Query struct {
			Search []struct {
				Title     string `json:"title"`
				PageID    int64  `json:"pageid"`
				Snippet   string `json:"snippet"`
				Timestamp string `json:"timestamp"`
			} `json:"search"`
		} `json:"query"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&parsed); err != nil {
		return nil, err
	}

	out := make([]*versusv1.WebSearchResult, 0, len(parsed.Query.Search))
	for _, item := range parsed.Query.Search {
		slug := strings.ReplaceAll(strings.TrimSpace(item.Title), " ", "_")
		pageURL := "https://en.wikipedia.org/wiki/" + url.PathEscape(slug)
		cleanSnip := cleanWhitespace(html.UnescapeString(htmlTagRe.ReplaceAllString(item.Snippet, " ")))
		out = append(out, &versusv1.WebSearchResult{
			Title:       strings.TrimSpace(item.Title),
			Url:         pageURL,
			Snippet:     cleanSnip,
			Engine:      "wikipedia",
			PublishedAt: item.Timestamp,
		})
	}
	return out, nil
}

func dedupeAndCap(in []*versusv1.WebSearchResult, maxResults int) []*versusv1.WebSearchResult {
	seen := make(map[string]bool, len(in))
	out := make([]*versusv1.WebSearchResult, 0, maxResults)
	for _, r := range in {
		if r == nil {
			continue
		}
		norm := normalizeResultURL(r.GetUrl())
		if norm == "" || seen[norm] {
			continue
		}
		seen[norm] = true
		out = append(out, r)
		if len(out) >= maxResults {
			break
		}
	}
	return out
}

func normalizeResultURL(raw string) string {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Scheme == "" || u.Host == "" {
		return strings.TrimSpace(raw)
	}
	u.Host = strings.ToLower(u.Host)
	u.Fragment = ""
	if u.Path != "/" {
		u.Path = strings.TrimRight(u.Path, "/")
	}
	return u.String()
}

func unwrapDDGURL(raw string) string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return ""
	}
	if strings.HasPrefix(raw, "//") {
		raw = "https:" + raw
	}
	if strings.HasPrefix(raw, "/") {
		raw = "https://duckduckgo.com" + raw
	}
	u, err := url.Parse(raw)
	if err != nil {
		return raw
	}
	if uddg := u.Query().Get("uddg"); uddg != "" {
		if decoded, err := url.QueryUnescape(uddg); err == nil && strings.HasPrefix(decoded, "http") {
			return decoded
		}
	}
	if strings.HasPrefix(u.Scheme, "http") {
		return raw
	}
	return ""
}

func getAttr(n *xhtml.Node, key string) string {
	for _, a := range n.Attr {
		if a.Key == key {
			return a.Val
		}
	}
	return ""
}

func hasClass(clsAttr, target string) bool {
	for _, part := range strings.Fields(clsAttr) {
		if part == target {
			return true
		}
	}
	return false
}

func nodeText(n *xhtml.Node) string {
	if n.Type == xhtml.TextNode {
		return n.Data
	}
	var b strings.Builder
	for c := n.FirstChild; c != nil; c = c.NextSibling {
		b.WriteString(nodeText(c))
	}
	return b.String()
}

func cleanWhitespace(s string) string {
	return strings.Join(strings.Fields(strings.TrimSpace(s)), " ")
}
