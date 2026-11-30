package search

import "github.com/versus-ai/versus/pkg/websearch"

const (
	DefaultMaxResults = websearch.DefaultMaxResults
	MaxAllowedResults = websearch.MaxAllowedResults
)

type Searcher = websearch.Searcher

func NewSearcher(searxngURL string) *Searcher {
	return websearch.NewSearcher(searxngURL)
}
