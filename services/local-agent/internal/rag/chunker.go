package rag

import (
	"crypto/sha256"
	"encoding/hex"
	"path"
	"regexp"
	"strings"
)

const (
	maxChunkLines   = 70
	maxChunkBytes   = 2800
	overlapLines    = 8
)

type ChunkDraft struct {
	FilePath      string
	StartLine     int
	EndLine       int
	SymbolName    string
	Language      string
	Content       string
	ContentSHA256 string
}

var (
	goSymbolRe     = regexp.MustCompile(`^(?:func\s+(?:\([^)]+\)\s*)?([A-Za-z0-9_]+)|type\s+([A-Za-z0-9_]+))`)
	tsSymbolRe     = regexp.MustCompile(`^(?:export\s+(?:default\s+)?)?(?:(?:async\s+)?function\s+([A-Za-z0-9_]+)|(?:class|interface|type|enum)\s+([A-Za-z0-9_]+)|const\s+([A-Za-z0-9_]+)\s*=)`)
	pySymbolRe     = regexp.MustCompile(`^\s*(?:(?:async\s+)?def\s+([A-Za-z0-9_]+)|class\s+([A-Za-z0-9_]+))`)
	protoSymbolRe  = regexp.MustCompile(`^\s*(?:service|message|enum)\s+([A-Za-z0-9_]+)`)
	mdHeadingRe    = regexp.MustCompile(`^(#{1,4})\s+(.+)$`)
)

func DetectLanguage(relPath string) string {
	switch strings.ToLower(path.Ext(relPath)) {
	case ".go":
		return "go"
	case ".ts":
		return "ts"
	case ".tsx":
		return "tsx"
	case ".js":
		return "js"
	case ".jsx":
		return "jsx"
	case ".py":
		return "python"
	case ".md", ".markdown":
		return "markdown"
	case ".proto":
		return "proto"
	case ".sql":
		return "sql"
	case ".json":
		return "json"
	case ".yml", ".yaml":
		return "yaml"
	case ".html", ".htm":
		return "html"
	case ".css", ".scss":
		return "css"
	case ".sh", ".bash":
		return "sh"
	case ".ps1":
		return "powershell"
	default:
		return "text"
	}
}

func matchSymbol(lang, line string) (string, bool) {
	var m []string
	switch lang {
	case "go":
		m = goSymbolRe.FindStringSubmatch(line)
	case "ts", "tsx", "js", "jsx":
		m = tsSymbolRe.FindStringSubmatch(line)
	case "python":
		m = pySymbolRe.FindStringSubmatch(line)
	case "proto":
		m = protoSymbolRe.FindStringSubmatch(line)
	case "markdown":
		if hm := mdHeadingRe.FindStringSubmatch(line); len(hm) >= 3 {
			return strings.TrimSpace(hm[2]), true
		}
		return "", false
	default:
		return "", false
	}
	for i := 1; i < len(m); i++ {
		if strings.TrimSpace(m[i]) != "" {
			return strings.TrimSpace(m[i]), true
		}
	}
	return "", false
}

// ChunkFile splits text into semantic code/markdown blocks with bounded size & line-overlap fallback.
func ChunkFile(relPath string, rawContent string) []ChunkDraft {
	normPath := strings.TrimLeft(strings.ReplaceAll(relPath, "\\", "/"), "/")
	normText := strings.ReplaceAll(rawContent, "\r\n", "\n")
	if strings.TrimSpace(normText) == "" {
		return nil
	}

	lang := DetectLanguage(normPath)
	lines := strings.Split(normText, "\n")

	type block struct {
		startIdx int
		endIdx   int // exclusive
		symbol   string
	}

	var blocks []block
	curStart := 0
	curSymbol := path.Base(normPath)

	for i, line := range lines {
		if sym, ok := matchSymbol(lang, line); ok {
			if i > curStart {
				segText := strings.TrimSpace(strings.Join(lines[curStart:i], "\n"))
				if segText != "" {
					blocks = append(blocks, block{startIdx: curStart, endIdx: i, symbol: curSymbol})
				}
			}
			curStart = i
			curSymbol = sym
		}
	}
	if curStart < len(lines) {
		segText := strings.TrimSpace(strings.Join(lines[curStart:], "\n"))
		if segText != "" {
			blocks = append(blocks, block{startIdx: curStart, endIdx: len(lines), symbol: curSymbol})
		}
	}

	var drafts []ChunkDraft
	for _, b := range blocks {
		subStart := b.startIdx
		for subStart < b.endIdx {
			subEnd := subStart
			byteCount := 0
			for subEnd < b.endIdx {
				nextBytes := len(lines[subEnd]) + 1
				if subEnd > subStart && (subEnd-subStart >= maxChunkLines || byteCount+nextBytes > maxChunkBytes) {
					break
				}
				byteCount += nextBytes
				subEnd++
			}
			text := strings.TrimSpace(strings.Join(lines[subStart:subEnd], "\n"))
			if text != "" {
				sum := sha256.Sum256([]byte(normPath + "\n" + b.symbol + "\n" + text))
				drafts = append(drafts, ChunkDraft{
					FilePath:      normPath,
					StartLine:     subStart + 1,
					EndLine:       subEnd,
					SymbolName:    b.symbol,
					Language:      lang,
					Content:       text,
					ContentSHA256: hex.EncodeToString(sum[:]),
				})
			}
			if subEnd >= b.endIdx {
				break
			}
			nextStart := subEnd - overlapLines
			if nextStart <= subStart {
				nextStart = subEnd
			}
			subStart = nextStart
		}
	}
	return drafts
}
