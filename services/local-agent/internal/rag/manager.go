package rag

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
)

const (
	defaultWatchPollInterval = 1 * time.Second
	defaultDebounceDelay     = 500 * time.Millisecond
	rrfConstantK             = 60.0
)

var queryTokenRe = regexp.MustCompile(`[A-Za-z0-9_]{2,}`)

type scannedFile struct {
	relPath string
	mtimeNs int64
	size    int64
	sha256  string
	content string
}

type fileStat struct {
	mtimeNs int64
	size    int64
}

type watcherHandle struct {
	cancel context.CancelFunc
	done   chan struct{}
}

type Manager struct {
	store    *storage.Store
	hub      *events.Hub
	embedder Embedder

	pollInterval  time.Duration
	debounceDelay time.Duration

	mu         sync.Mutex
	indexMu    sync.Mutex // serializes SQLite WAL write phases cleanly
	watchers   map[string]*watcherHandle
	indexRuns  atomic.Int64
	closed     bool
}

func NewManager(store *storage.Store, hub *events.Hub, embedder Embedder) *Manager {
	return &Manager{
		store:         store,
		hub:           hub,
		embedder:      embedder,
		pollInterval:  defaultWatchPollInterval,
		debounceDelay: defaultDebounceDelay,
		watchers:      make(map[string]*watcherHandle),
	}
}

func (m *Manager) SetTimingForTest(pollInterval, debounceDelay time.Duration) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if pollInterval > 0 {
		m.pollInterval = pollInterval
	}
	if debounceDelay > 0 {
		m.debounceDelay = debounceDelay
	}
}

func (m *Manager) IndexRunCount() int64 {
	return m.indexRuns.Load()
}

func (m *Manager) IsWatcherActive(workspaceID string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	_, ok := m.watchers[workspaceID]
	return ok
}

func (m *Manager) StartWatchersForExistingWorkspaces(ctx context.Context) {
	list, err := m.store.ListWorkspaces(ctx)
	if err != nil {
		return
	}
	for _, ws := range list {
		if ws.GetRagEnabled() {
			m.StartWatcher(ws.GetId(), ws.GetRootPath())
		}
	}
}

func (m *Manager) StartWatcher(workspaceID, rootPath string) {
	m.mu.Lock()
	if m.closed {
		m.mu.Unlock()
		return
	}
	if old, exists := m.watchers[workspaceID]; exists {
		old.cancel()
		delete(m.watchers, workspaceID)
		m.mu.Unlock()
		<-old.done
		m.mu.Lock()
		if m.closed {
			m.mu.Unlock()
			return
		}
	}
	poll := m.pollInterval
	debounce := m.debounceDelay
	ctx, cancel := context.WithCancel(context.Background())
	h := &watcherHandle{cancel: cancel, done: make(chan struct{})}
	m.watchers[workspaceID] = h
	m.mu.Unlock()

	go m.watchLoop(ctx, h, workspaceID, rootPath, poll, debounce)
}

func (m *Manager) StopWatcher(workspaceID string) {
	m.mu.Lock()
	h, ok := m.watchers[workspaceID]
	if ok {
		delete(m.watchers, workspaceID)
	}
	m.mu.Unlock()
	if ok {
		h.cancel()
		<-h.done
	}
}

func (m *Manager) Close() {
	m.mu.Lock()
	m.closed = true
	handles := make([]*watcherHandle, 0, len(m.watchers))
	for id, h := range m.watchers {
		handles = append(handles, h)
		delete(m.watchers, id)
	}
	m.mu.Unlock()

	for _, h := range handles {
		h.cancel()
	}
	for _, h := range handles {
		<-h.done
	}
}

func (m *Manager) watchLoop(ctx context.Context, h *watcherHandle, workspaceID, rootPath string, poll, debounce time.Duration) {
	defer close(h.done)

	prevSnap, _ := snapshotTree(rootPath)
	ticker := time.NewTicker(poll)
	defer ticker.Stop()

	var debounceTimer *time.Timer
	var debounceC <-chan time.Time
	resetDebounce := func() {
		if debounceTimer == nil {
			debounceTimer = time.NewTimer(debounce)
			debounceC = debounceTimer.C
		} else {
			if !debounceTimer.Stop() {
				select {
				case <-debounceTimer.C:
				default:
				}
			}
			debounceTimer.Reset(debounce)
		}
	}

	for {
		select {
		case <-ctx.Done():
			if debounceTimer != nil {
				debounceTimer.Stop()
			}
			return

		case <-ticker.C:
			curSnap, err := snapshotTree(rootPath)
			if err != nil {
				continue
			}
			if !snapshotsEqual(prevSnap, curSnap) {
				prevSnap = curSnap
				resetDebounce()
			}

		case <-debounceC:
			debounceC = nil
			debounceTimer = nil
			_, _ = m.IndexWorkspace(ctx, workspaceID, false, nil)
			if refreshed, err := snapshotTree(rootPath); err == nil {
				prevSnap = refreshed
			}
		}
	}
}

func snapshotTree(rootPath string) (map[string]fileStat, error) {
	matcher := NewMatcher(rootPath)
	out := make(map[string]fileStat)
	err := filepath.WalkDir(rootPath, func(p string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if p == rootPath {
			return nil
		}
		rel, err := filepath.Rel(rootPath, p)
		if err != nil {
			return nil
		}
		relSlash := filepath.ToSlash(rel)
		if d.IsDir() {
			if matcher.IsIgnored(relSlash, true) {
				return filepath.SkipDir
			}
			matcher.LoadGitignore(p, relSlash)
			return nil
		}
		if matcher.IsIgnored(relSlash, false) {
			return nil
		}
		info, err := d.Info()
		if err != nil || info.Size() > MaxIndexableFileSize {
			return nil
		}
		out[relSlash] = fileStat{
			mtimeNs: info.ModTime().UnixNano(),
			size:    info.Size(),
		}
		return nil
	})
	return out, err
}

func snapshotsEqual(a, b map[string]fileStat) bool {
	if len(a) != len(b) {
		return false
	}
	for k, va := range a {
		vb, ok := b[k]
		if !ok || va != vb {
			return false
		}
	}
	return true
}

func (m *Manager) GetStatus(ctx context.Context, workspaceID string) (*versusv1.RagStatusResponse, error) {
	if strings.TrimSpace(workspaceID) == "" {
		return nil, errors.New("workspace_id is required")
	}
	db := m.store.DB()
	resp := &versusv1.RagStatusResponse{
		WorkspaceId:   workspaceID,
		State:         "IDLE",
		WatcherActive: m.IsWatcherActive(workspaceID),
	}
	var st string
	var files, chunks int32
	var lastUnix int64
	err := db.QueryRowContext(ctx,
		`SELECT state, indexed_files, indexed_chunks, last_indexed_unix FROM rag_workspace_state WHERE workspace_id = ?`,
		workspaceID,
	).Scan(&st, &files, &chunks, &lastUnix)
	if err == nil {
		resp.State = st
		resp.IndexedFiles = files
		resp.IndexedChunks = chunks
		resp.LastIndexedUnix = lastUnix
	} else if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	return resp, nil
}

func (m *Manager) setWorkspaceState(ctx context.Context, workspaceID, state string, files, chunks int32, errMsg string) {
	now := time.Now().Unix()
	lastUnix := int64(0)
	if state == "READY" {
		lastUnix = now
	}
	_, _ = m.store.DB().ExecContext(ctx, `
	INSERT INTO rag_workspace_state (workspace_id, state, indexed_files, indexed_chunks, last_indexed_unix, last_error)
	VALUES (?, ?, ?, ?, ?, ?)
	ON CONFLICT(workspace_id) DO UPDATE SET
		state = excluded.state,
		indexed_files = excluded.indexed_files,
		indexed_chunks = excluded.indexed_chunks,
		last_indexed_unix = CASE WHEN excluded.last_indexed_unix > 0 THEN excluded.last_indexed_unix ELSE rag_workspace_state.last_indexed_unix END,
		last_error = excluded.last_error
	`, workspaceID, state, files, chunks, lastUnix, errMsg)
}

func (m *Manager) IndexWorkspace(
	ctx context.Context,
	workspaceID string,
	forceRebuild bool,
	onProgress func(*versusv1.RagIndexProgress),
) (*versusv1.RagStatusResponse, error) {
	m.indexMu.Lock()
	defer m.indexMu.Unlock()

	ws, err := m.store.GetWorkspace(ctx, workspaceID)
	if err != nil {
		return nil, err
	}

	emitProgress := func(state string, scanned, indexed, chunks int32, currentFile string) {
		p := &versusv1.RagIndexProgress{
			WorkspaceId:   workspaceID,
			State:         state,
			FilesScanned:  scanned,
			FilesIndexed:  indexed,
			ChunksIndexed: chunks,
			CurrentFile:   currentFile,
		}
		if onProgress != nil {
			onProgress(p)
		}
		if m.hub != nil {
			m.hub.Publish("rag.progress", "", p)
		}
	}

	emitProgress("SCANNING", 0, 0, 0, "")

	diskFiles, scannedCount, err := scanEligibleFiles(ws.GetRootPath())
	if err != nil {
		m.setWorkspaceState(ctx, workspaceID, "ERROR", 0, 0, err.Error())
		return nil, err
	}

	db := m.store.DB()
	existingFiles := make(map[string]struct {
		mtimeNs int64
		size    int64
		sha     string
	})
	rows, err := db.QueryContext(ctx,
		`SELECT rel_path, mtime_ns, size_bytes, sha256 FROM rag_files WHERE workspace_id = ?`, workspaceID,
	)
	if err != nil {
		m.setWorkspaceState(ctx, workspaceID, "ERROR", 0, 0, err.Error())
		return nil, err
	}
	for rows.Next() {
		var rp, sha string
		var mt, sz int64
		if scanErr := rows.Scan(&rp, &mt, &sz, &sha); scanErr == nil {
			existingFiles[rp] = struct {
				mtimeNs int64
				size    int64
				sha     string
			}{mtimeNs: mt, size: sz, sha: sha}
		}
	}
	_ = rows.Close()

	// Identify deletions (files removed or newly ignored).
	var deletedPaths []string
	for oldRel := range existingFiles {
		if _, stillPresent := diskFiles[oldRel]; !stillPresent || forceRebuild {
			deletedPaths = append(deletedPaths, oldRel)
		}
	}

	// Identify files needing (re)indexing.
	var toIndex []scannedFile
	for rel, f := range diskFiles {
		if forceRebuild {
			toIndex = append(toIndex, f)
			continue
		}
		prev, ok := existingFiles[rel]
		if !ok || prev.mtimeNs != f.mtimeNs || prev.size != f.size || prev.sha != f.sha256 {
			toIndex = append(toIndex, f)
			if ok {
				deletedPaths = append(deletedPaths, rel)
			}
		}
	}

	// Fast path: nothing added, modified, or removed since last index (prevents watcher ticks from clobbering READY -> INDEXING).
	if !forceRebuild && len(toIndex) == 0 && len(deletedPaths) == 0 {
		var curFiles, curChunks int32
		_ = db.QueryRowContext(ctx, `SELECT COUNT(*) FROM rag_files WHERE workspace_id = ?`, workspaceID).Scan(&curFiles)
		_ = db.QueryRowContext(ctx, `SELECT COUNT(*) FROM rag_chunks WHERE workspace_id = ?`, workspaceID).Scan(&curChunks)
		m.setWorkspaceState(ctx, workspaceID, "READY", curFiles, curChunks, "")
		emitProgress("READY", scannedCount, curFiles, curChunks, "")
		return &versusv1.RagStatusResponse{
			WorkspaceId:     workspaceID,
			State:           "READY",
			WatcherActive:   m.IsWatcherActive(workspaceID),
			IndexedFiles:    curFiles,
			IndexedChunks:   curChunks,
			LastIndexedUnix: time.Now().Unix(),
		}, nil
	}

	m.setWorkspaceState(ctx, workspaceID, "INDEXING", int32(len(existingFiles)), 0, "")
	sort.Slice(toIndex, func(i, j int) bool { return toIndex[i].relPath < toIndex[j].relPath })

	// Build semantic chunks & resolve embeddings from cache or live embedder.
	type readyChunk struct {
		draft ChunkDraft
		model string
		blob  []byte
	}
	fileChunksMap := make(map[string][]readyChunk, len(toIndex))
	uncachedIdxBySHA := make(map[string]string) // sha256 -> content
	var uncachedSHAs []string

	for _, f := range toIndex {
		drafts := ChunkFile(f.relPath, f.content)
		list := make([]readyChunk, 0, len(drafts))
		for _, d := range drafts {
			list = append(list, readyChunk{draft: d})
			if _, seen := uncachedIdxBySHA[d.ContentSHA256]; !seen {
				uncachedIdxBySHA[d.ContentSHA256] = d.Content
				uncachedSHAs = append(uncachedSHAs, d.ContentSHA256)
			}
		}
		fileChunksMap[f.relPath] = list
	}

	// Check persistent embedding cache.
	type cachedEmb struct {
		model string
		blob  []byte
	}
	resolvedEmbs := make(map[string]cachedEmb)
	var missingSHAs []string
	var missingTexts []string

	for _, sha := range uncachedSHAs {
		var model string
		var blob []byte
		qErr := db.QueryRowContext(ctx,
			`SELECT model, vector_blob FROM rag_embedding_cache WHERE content_sha256 = ? LIMIT 1`, sha,
		).Scan(&model, &blob)
		if qErr == nil && len(blob) > 0 {
			resolvedEmbs[sha] = cachedEmb{model: model, blob: blob}
		} else {
			missingSHAs = append(missingSHAs, sha)
			missingTexts = append(missingTexts, uncachedIdxBySHA[sha])
		}
	}

	if len(missingTexts) > 0 {
		emitProgress("EMBEDDING", scannedCount, 0, 0, "")
		usedModel, vecs, embErr := m.embedder.EmbedBatch(ctx, missingTexts)
		if embErr != nil {
			m.setWorkspaceState(ctx, workspaceID, "ERROR", 0, 0, embErr.Error())
			return nil, fmt.Errorf("semantic embedding failed: %w", embErr)
		}
		now := time.Now().Unix()
		for i, sha := range missingSHAs {
			blob := EncodeVector(vecs[i])
			resolvedEmbs[sha] = cachedEmb{model: usedModel, blob: blob}
			_, _ = db.ExecContext(ctx, `
			INSERT INTO rag_embedding_cache (content_sha256, model, dim, vector_blob, updated_at_unix)
			VALUES (?, ?, ?, ?, ?)
			ON CONFLICT(content_sha256, model) DO UPDATE SET
				dim = excluded.dim,
				vector_blob = excluded.vector_blob,
				updated_at_unix = excluded.updated_at_unix
			`, sha, usedModel, len(vecs[i]), blob, now)
		}
	}

	// Apply deletions and insertions transactionally.
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		m.setWorkspaceState(ctx, workspaceID, "ERROR", 0, 0, err.Error())
		return nil, err
	}
	defer func() { _ = tx.Rollback() }()

	if forceRebuild {
		_, _ = tx.ExecContext(ctx, `DELETE FROM rag_chunks_fts WHERE workspace_id = ?`, workspaceID)
		_, _ = tx.ExecContext(ctx, `DELETE FROM rag_chunks WHERE workspace_id = ?`, workspaceID)
		_, _ = tx.ExecContext(ctx, `DELETE FROM rag_files WHERE workspace_id = ?`, workspaceID)
	} else {
		for _, delRel := range deletedPaths {
			_, _ = tx.ExecContext(ctx,
				`DELETE FROM rag_chunks_fts WHERE workspace_id = ? AND chunk_id IN (SELECT chunk_id FROM rag_chunks WHERE workspace_id = ? AND file_path = ?)`,
				workspaceID, workspaceID, delRel,
			)
			_, _ = tx.ExecContext(ctx, `DELETE FROM rag_chunks WHERE workspace_id = ? AND file_path = ?`, workspaceID, delRel)
			_, _ = tx.ExecContext(ctx, `DELETE FROM rag_files WHERE workspace_id = ? AND rel_path = ?`, workspaceID, delRel)
		}
	}

	now := time.Now().Unix()
	var totalNewChunks int32
	for idx, f := range toIndex {
		if _, err := tx.ExecContext(ctx, `
		INSERT INTO rag_files (workspace_id, rel_path, mtime_ns, size_bytes, sha256, indexed_at_unix)
		VALUES (?, ?, ?, ?, ?, ?)
		ON CONFLICT(workspace_id, rel_path) DO UPDATE SET
			mtime_ns = excluded.mtime_ns,
			size_bytes = excluded.size_bytes,
			sha256 = excluded.sha256,
			indexed_at_unix = excluded.indexed_at_unix
		`, workspaceID, f.relPath, f.mtimeNs, f.size, f.sha256, now); err != nil {
			return nil, fmt.Errorf("upsert rag_files %s: %w", f.relPath, err)
		}

		for _, item := range fileChunksMap[f.relPath] {
			emb := resolvedEmbs[item.draft.ContentSHA256]
			cid := uuid.NewString()
			if _, err := tx.ExecContext(ctx, `
			INSERT INTO rag_chunks (chunk_id, workspace_id, file_path, start_line, end_line, symbol_name, language, content, content_sha256, embed_model, vector_blob)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
			`, cid, workspaceID, item.draft.FilePath, item.draft.StartLine, item.draft.EndLine,
				item.draft.SymbolName, item.draft.Language, item.draft.Content, item.draft.ContentSHA256, emb.model, emb.blob); err != nil {
				return nil, fmt.Errorf("insert rag_chunks %s: %w", f.relPath, err)
			}
			if _, err := tx.ExecContext(ctx, `
			INSERT INTO rag_chunks_fts (chunk_id, workspace_id, symbol_name, file_path, content)
			VALUES (?, ?, ?, ?, ?)
			`, cid, workspaceID, item.draft.SymbolName, item.draft.FilePath, item.draft.Content); err != nil {
				return nil, fmt.Errorf("insert rag_chunks_fts %s: %w", f.relPath, err)
			}
			totalNewChunks++
		}
		emitProgress("INDEXING", scannedCount, int32(idx+1), totalNewChunks, f.relPath)
	}

	if err := tx.Commit(); err != nil {
		m.setWorkspaceState(ctx, workspaceID, "ERROR", 0, 0, err.Error())
		return nil, err
	}

	var indexedFiles, indexedChunks int32
	_ = db.QueryRowContext(ctx, `SELECT COUNT(*) FROM rag_files WHERE workspace_id = ?`, workspaceID).Scan(&indexedFiles)
	_ = db.QueryRowContext(ctx, `SELECT COUNT(*) FROM rag_chunks WHERE workspace_id = ?`, workspaceID).Scan(&indexedChunks)

	m.setWorkspaceState(ctx, workspaceID, "READY", indexedFiles, indexedChunks, "")
	m.indexRuns.Add(1)
	emitProgress("READY", scannedCount, indexedFiles, indexedChunks, "")

	statusResp := &versusv1.RagStatusResponse{
		WorkspaceId:     workspaceID,
		State:           "READY",
		WatcherActive:   m.IsWatcherActive(workspaceID),
		IndexedFiles:    indexedFiles,
		IndexedChunks:   indexedChunks,
		LastIndexedUnix: time.Now().Unix(),
	}
	if m.hub != nil {
		m.hub.Publish("rag.indexed", "", statusResp)
	}
	return statusResp, nil
}

func scanEligibleFiles(rootPath string) (map[string]scannedFile, int32, error) {
	matcher := NewMatcher(rootPath)
	out := make(map[string]scannedFile)
	var scanned int32

	err := filepath.WalkDir(rootPath, func(p string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if p == rootPath {
			return nil
		}
		rel, err := filepath.Rel(rootPath, p)
		if err != nil {
			return nil
		}
		relSlash := filepath.ToSlash(rel)
		if d.IsDir() {
			if matcher.IsIgnored(relSlash, true) {
				return filepath.SkipDir
			}
			matcher.LoadGitignore(p, relSlash)
			return nil
		}
		scanned++
		if matcher.IsIgnored(relSlash, false) {
			return nil
		}
		info, err := d.Info()
		if err != nil || info.Size() <= 0 || info.Size() > MaxIndexableFileSize {
			return nil
		}
		raw, err := os.ReadFile(p)
		if err != nil || IsBinaryContent(raw) {
			return nil
		}
		sum := sha256.Sum256(raw)
		out[relSlash] = scannedFile{
			relPath: relSlash,
			mtimeNs: info.ModTime().UnixNano(),
			size:    info.Size(),
			sha256:  hex.EncodeToString(sum[:]),
			content: string(raw),
		}
		return nil
	})
	return out, scanned, err
}

func buildFTS5Query(rawQuery string) string {
	tokens := queryTokenRe.FindAllString(rawQuery, -1)
	if len(tokens) == 0 {
		return ""
	}
	seen := make(map[string]bool, len(tokens))
	parts := make([]string, 0, len(tokens))
	for _, tok := range tokens {
		low := strings.ToLower(tok)
		if seen[low] {
			continue
		}
		seen[low] = true
		parts = append(parts, `"`+strings.ReplaceAll(tok, `"`, "")+`"`)
	}
	return strings.Join(parts, " OR ")
}

func (m *Manager) Query(ctx context.Context, workspaceID, query string, topK int32) (*versusv1.QueryRagResponse, error) {
	start := time.Now()
	if strings.TrimSpace(workspaceID) == "" {
		return nil, errors.New("workspace_id is required")
	}
	cleanQ := strings.TrimSpace(query)
	if cleanQ == "" {
		return nil, errors.New("query must not be empty")
	}
	if topK <= 0 {
		topK = 8
	}
	if topK > 50 {
		topK = 50
	}

	db := m.store.DB()

	// Check whether workspace has any indexed chunks.
	var totalChunks int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM rag_chunks WHERE workspace_id = ?`, workspaceID).Scan(&totalChunks); err != nil {
		return nil, err
	}
	if totalChunks == 0 {
		return &versusv1.QueryRagResponse{
			Chunks:     nil,
			DurationMs: time.Since(start).Milliseconds(),
		}, nil
	}

	// 1. SQLite FTS5 / BM25 branch
	bm25Scores := make(map[string]float64)
	bm25Ranks := make(map[string]int)
	if ftsExpr := buildFTS5Query(cleanQ); ftsExpr != "" {
		ftsRows, ftsErr := db.QueryContext(ctx, `
		SELECT chunk_id, -bm25(rag_chunks_fts, 0.0, 0.0, 5.0, 2.0, 1.0) AS score
		FROM rag_chunks_fts
		WHERE workspace_id = ? AND rag_chunks_fts MATCH ?
		ORDER BY bm25(rag_chunks_fts, 0.0, 0.0, 5.0, 2.0, 1.0) ASC
		LIMIT 50
		`, workspaceID, ftsExpr)
		if ftsErr == nil {
			rank := 1
			for ftsRows.Next() {
				var cid string
				var sc float64
				if scanErr := ftsRows.Scan(&cid, &sc); scanErr == nil {
					if sc < 0 {
						sc = 0
					}
					bm25Scores[cid] = sc
					bm25Ranks[cid] = rank
					rank++
				}
			}
			_ = ftsRows.Close()
		}
	}

	// 2. Live Semantic Vector Similarity branch (with SQLite query cache)
	qSum := sha256.Sum256([]byte("QUERY:" + cleanQ))
	qSHA := hex.EncodeToString(qSum[:])

	var qVec []float32
	var cachedBlob []byte
	var cachedModel string
	if err := db.QueryRowContext(ctx,
		`SELECT model, vector_blob FROM rag_embedding_cache WHERE content_sha256 = ? LIMIT 1`, qSHA,
	).Scan(&cachedModel, &cachedBlob); err == nil && len(cachedBlob) > 0 {
		qVec = DecodeVector(cachedBlob)
	}
	if len(qVec) == 0 {
		usedModel, vecs, embErr := m.embedder.EmbedBatch(ctx, []string{cleanQ})
		if embErr != nil {
			return nil, fmt.Errorf("embed query failed: %w", embErr)
		}
		qVec = vecs[0]
		_, _ = db.ExecContext(ctx, `
		INSERT INTO rag_embedding_cache (content_sha256, model, dim, vector_blob, updated_at_unix)
		VALUES (?, ?, ?, ?, ?)
		ON CONFLICT(content_sha256, model) DO UPDATE SET
			dim = excluded.dim,
			vector_blob = excluded.vector_blob,
			updated_at_unix = excluded.updated_at_unix
		`, qSHA, usedModel, len(qVec), EncodeVector(qVec), time.Now().Unix())
	}

	type vecHit struct {
		cid   string
		score float64
	}
	var vecHits []vecHit
	chunkRows, err := db.QueryContext(ctx,
		`SELECT chunk_id, vector_blob FROM rag_chunks WHERE workspace_id = ?`, workspaceID,
	)
	if err != nil {
		return nil, err
	}
	for chunkRows.Next() {
		var cid string
		var blob []byte
		if scanErr := chunkRows.Scan(&cid, &blob); scanErr == nil {
			cVec := DecodeVector(blob)
			if sim := CosineSimilarity(qVec, cVec); sim > 0 {
				vecHits = append(vecHits, vecHit{cid: cid, score: sim})
			}
		}
	}
	_ = chunkRows.Close()

	sort.Slice(vecHits, func(i, j int) bool { return vecHits[i].score > vecHits[j].score })
	if len(vecHits) > 50 {
		vecHits = vecHits[:50]
	}

	vecScores := make(map[string]float64, len(vecHits))
	vecRanks := make(map[string]int, len(vecHits))
	for idx, h := range vecHits {
		vecScores[h.cid] = h.score
		vecRanks[h.cid] = idx + 1
	}

	// 3. Reciprocal Rank Fusion (RRF) over union of BM25 & Vector hits
	candidateSet := make(map[string]bool, len(bm25Ranks)+len(vecRanks))
	for cid := range bm25Ranks {
		candidateSet[cid] = true
	}
	for cid := range vecRanks {
		candidateSet[cid] = true
	}

	qTokens := make(map[string]bool)
	for _, t := range queryTokenRe.FindAllString(cleanQ, -1) {
		qTokens[strings.ToLower(t)] = true
	}

	type scoredChunk struct {
		chunk *versusv1.RagChunk
		rrf   float64
	}
	results := make([]scoredChunk, 0, len(candidateSet))

	for cid := range candidateSet {
		var ch versusv1.RagChunk
		err := db.QueryRowContext(ctx, `
		SELECT chunk_id, workspace_id, file_path, start_line, end_line, symbol_name, language, content
		FROM rag_chunks WHERE chunk_id = ?
		`, cid).Scan(
			&ch.ChunkId, &ch.WorkspaceId, &ch.FilePath, &ch.StartLine, &ch.EndLine,
			&ch.SymbolName, &ch.Language, &ch.Content,
		)
		if err != nil {
			continue
		}

		rrf := 0.0
		if vr := vecRanks[cid]; vr > 0 {
			rrf += 1.0 / (rrfConstantK + float64(vr))
		}
		if br := bm25Ranks[cid]; br > 0 {
			rrf += 1.0 / (rrfConstantK + float64(br))
		}
		if qTokens[strings.ToLower(ch.SymbolName)] {
			rrf += 0.005
		}

		ch.Bm25Score = bm25Scores[cid]
		ch.VectorScore = vecScores[cid]
		ch.Score = rrf
		results = append(results, scoredChunk{chunk: &ch, rrf: rrf})
	}

	sort.Slice(results, func(i, j int) bool {
		if results[i].rrf != results[j].rrf {
			return results[i].rrf > results[j].rrf
		}
		return results[i].chunk.ChunkId < results[j].chunk.ChunkId
	})

	limit := int(topK)
	if len(results) > limit {
		results = results[:limit]
	}

	out := make([]*versusv1.RagChunk, len(results))
	for i, r := range results {
		out[i] = r.chunk
	}

	return &versusv1.QueryRagResponse{
		Chunks:     out,
		DurationMs: time.Since(start).Milliseconds(),
	}, nil
}
