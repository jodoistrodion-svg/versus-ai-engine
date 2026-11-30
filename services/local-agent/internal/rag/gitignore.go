package rag

import (
	"bufio"
	"bytes"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
)

const MaxIndexableFileSize = 512 * 1024 // 512 KiB

var defaultIgnoredDirs = map[string]bool{
	".git":                true,
	".hg":                 true,
	".svn":                true,
	"node_modules":        true,
	"dist":                true,
	"dist_electron":       true,
	"dist-test":           true,
	"out":                 true,
	"build":               true,
	"bin":                 true,
	"venv":                true,
	".venv":               true,
	"__pycache__":         true,
	".pytest_cache":       true,
	"chrome_profile":      true,
	"chrome_cdp_profiles": true,
	"data":                true,
	"logs":                true,
}

var defaultBinaryExts = map[string]bool{
	".exe": true, ".dll": true, ".so": true, ".dylib": true, ".bin": true,
	".db": true, ".sqlite": true, ".sqlite3": true, ".db-wal": true, ".db-shm": true,
	".png": true, ".jpg": true, ".jpeg": true, ".gif": true, ".webp": true, ".ico": true,
	".mp4": true, ".mp3": true, ".wav": true, ".avi": true, ".mov": true,
	".zip": true, ".tar": true, ".gz": true, ".7z": true, ".rar": true,
	".pdf": true, ".woff": true, ".woff2": true, ".ttf": true, ".eot": true,
	".pyc": true, ".pyo": true, ".pyd": true, ".o": true, ".a": true,
	".lock": true, ".tsbuildinfo": true, ".asar": true,
}

type gitignoreRule struct {
	baseRel  string // forward-slash dir relative to workspace root
	negate   bool
	dirOnly  bool
	anchored bool
	hasSlash bool
	regex    *regexp.Regexp
}

// Matcher evaluates `.gitignore` rules, built-in skip directories, binary extensions, and file size caps.
type Matcher struct {
	rules []gitignoreRule
}

func NewMatcher(workspaceRoot string) *Matcher {
	m := &Matcher{}
	m.LoadGitignore(workspaceRoot, "")
	return m
}

func (m *Matcher) LoadGitignore(dirAbs, relPrefix string) {
	giPath := filepath.Join(dirAbs, ".gitignore")
	f, err := os.Open(giPath)
	if err != nil {
		return
	}
	defer f.Close()

	base := strings.Trim(filepath.ToSlash(relPrefix), "/")
	if base == "." {
		base = ""
	}

	sc := bufio.NewScanner(f)
	for sc.Scan() {
		line := strings.TrimRight(sc.Text(), "\r\n")
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		rule, ok := compileRule(base, trimmed)
		if ok {
			m.rules = append(m.rules, rule)
		}
	}
}

func compileRule(baseRel, pat string) (gitignoreRule, bool) {
	var r gitignoreRule
	r.baseRel = baseRel

	if strings.HasPrefix(pat, "!") {
		r.negate = true
		pat = strings.TrimPrefix(pat, "!")
	}
	pat = strings.ReplaceAll(pat, "\\", "/")
	if strings.HasSuffix(pat, "/") {
		r.dirOnly = true
		pat = strings.TrimSuffix(pat, "/")
	}
	if strings.HasPrefix(pat, "/") {
		r.anchored = true
		pat = strings.TrimPrefix(pat, "/")
	}
	if pat == "" {
		return r, false
	}
	r.hasSlash = strings.Contains(pat, "/")

	reStr := globToRegex(pat)
	var fullPattern string
	if r.anchored || r.hasSlash {
		fullPattern = "^" + reStr + "$"
	} else {
		// Unanchored basename rule matches at root or in any subdir.
		fullPattern = "(?:^|.*/)" + reStr + "$"
	}

	compiled, err := regexp.Compile(fullPattern)
	if err != nil {
		return r, false
	}
	r.regex = compiled
	return r, true
}

func globToRegex(glob string) string {
	var b strings.Builder
	i := 0
	for i < len(glob) {
		if i+2 < len(glob) && glob[i:i+3] == "**/" {
			b.WriteString("(?:.*/)?")
			i += 3
			continue
		}
		if i+1 < len(glob) && glob[i:i+2] == "**" {
			b.WriteString(".*")
			i += 2
			continue
		}
		switch glob[i] {
		case '*':
			b.WriteString("[^/]*")
		case '?':
			b.WriteString("[^/]")
		default:
			b.WriteString(regexp.QuoteMeta(string(glob[i])))
		}
		i++
	}
	return b.String()
}

// IsIgnored checks relative path (forward slashes) using built-in skips + `.gitignore` rules (last match wins).
func (m *Matcher) IsIgnored(relPath string, isDir bool) bool {
	rel := strings.Trim(filepath.ToSlash(relPath), "/")
	if rel == "" || rel == "." {
		return false
	}

	parts := strings.Split(rel, "/")
	for idx, seg := range parts {
		isSegDir := isDir || idx < len(parts)-1
		if isSegDir && defaultIgnoredDirs[strings.ToLower(seg)] {
			return true
		}
	}

	if !isDir {
		ext := strings.ToLower(path.Ext(rel))
		if defaultBinaryExts[ext] {
			return true
		}
	}

	ignored := false
	for _, r := range m.rules {
		targetRel := rel
		if r.baseRel != "" {
			prefix := r.baseRel + "/"
			if !strings.HasPrefix(rel, prefix) {
				continue
			}
			targetRel = strings.TrimPrefix(rel, prefix)
		}
		if m.ruleMatches(r, targetRel, isDir) {
			ignored = !r.negate
		}
	}
	return ignored
}

func (m *Matcher) ruleMatches(r gitignoreRule, rel string, isDir bool) bool {
	if r.dirOnly {
		// Directory-only rule matches the dir itself or any descendant beneath it.
		parts := strings.Split(rel, "/")
		limit := len(parts) - 1
		if isDir {
			limit = len(parts)
		}
		cur := ""
		for i := 0; i < limit; i++ {
			if i == 0 {
				cur = parts[i]
			} else {
				cur += "/" + parts[i]
			}
			if r.regex.MatchString(cur) {
				return true
			}
		}
		return false
	}
	if r.regex.MatchString(rel) {
		return true
	}
	// If any parent directory matches an un-negated non-dirOnly pattern, descendants are ignored.
	if !r.negate {
		parts := strings.Split(rel, "/")
		cur := ""
		for i := 0; i < len(parts)-1; i++ {
			if i == 0 {
				cur = parts[i]
			} else {
				cur += "/" + parts[i]
			}
			if r.regex.MatchString(cur) {
				return true
			}
		}
	}
	return false
}

// IsBinaryContent sniffs up to 4096 bytes for NUL bytes.
func IsBinaryContent(data []byte) bool {
	n := len(data)
	if n > 4096 {
		n = 4096
	}
	return bytes.IndexByte(data[:n], 0) >= 0
}
