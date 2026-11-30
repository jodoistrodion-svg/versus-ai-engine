package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	_ "modernc.org/sqlite"
)

var (
	ErrNotFound      = errors.New("record not found")
	ErrAlreadyExists = errors.New("record already exists")
)

// Store manages the local desktop agent's SQLite WAL database.
type Store struct {
	db     *sql.DB
	dbPath string
}

// Open initializes or opens the local SQLite database with WAL mode and runs schema migrations.
func Open(dataDir string) (*Store, error) {
	if err := os.MkdirAll(dataDir, 0o700); err != nil {
		return nil, fmt.Errorf("create data dir: %w", err)
	}
	dbPath := filepath.Join(dataDir, "local_agent.db")
	dsn := fmt.Sprintf("file:%s?_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)&_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)", filepath.ToSlash(dbPath))

	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open sqlite db: %w", err)
	}
	// SQLite WAL handles concurrent reads cleanly, while serializing writers via pool limit prevents SQLITE_BUSY under bursts.
	db.SetMaxOpenConns(1)

	s := &Store{db: db, dbPath: dbPath}
	if err := s.configureAndMigrate(context.Background()); err != nil {
		_ = db.Close()
		return nil, err
	}
	return s, nil
}

func (s *Store) configureAndMigrate(ctx context.Context) error {
	pragmas := []string{
		"PRAGMA journal_mode=WAL;",
		"PRAGMA busy_timeout=5000;",
		"PRAGMA foreign_keys=ON;",
		"PRAGMA synchronous=NORMAL;",
	}
	for _, p := range pragmas {
		if _, err := s.db.ExecContext(ctx, p); err != nil {
			return fmt.Errorf("apply pragma %q: %w", p, err)
		}
	}

	schema := `
CREATE TABLE IF NOT EXISTS workspaces (
	id TEXT PRIMARY KEY,
	name TEXT NOT NULL,
	root_path TEXT NOT NULL UNIQUE,
	rag_enabled INTEGER NOT NULL DEFAULT 1,
	created_at_unix INTEGER NOT NULL,
	updated_at_unix INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
	id TEXT PRIMARY KEY,
	timestamp_unix INTEGER NOT NULL,
	workspace_id TEXT NOT NULL DEFAULT '',
	session_id TEXT NOT NULL DEFAULT '',
	tool_kind INTEGER NOT NULL,
	target TEXT NOT NULL,
	payload_json TEXT NOT NULL DEFAULT '{}',
	decision INTEGER NOT NULL,
	outcome TEXT NOT NULL,
	error_message TEXT NOT NULL DEFAULT '',
	duration_ms INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_audit_events_ts ON audit_events(timestamp_unix DESC);
CREATE INDEX IF NOT EXISTS idx_audit_events_ws ON audit_events(workspace_id, timestamp_unix DESC);
CREATE INDEX IF NOT EXISTS idx_audit_events_sess ON audit_events(session_id, timestamp_unix DESC);

CREATE TABLE IF NOT EXISTS encrypted_secrets (
	namespace TEXT NOT NULL,
	key TEXT NOT NULL,
	ciphertext BLOB NOT NULL,
	backend TEXT NOT NULL,
	updated_at_unix INTEGER NOT NULL,
	PRIMARY KEY (namespace, key)
);

CREATE TABLE IF NOT EXISTS rag_files (
	workspace_id TEXT NOT NULL,
	rel_path TEXT NOT NULL,
	mtime_ns INTEGER NOT NULL,
	size_bytes INTEGER NOT NULL,
	sha256 TEXT NOT NULL,
	indexed_at_unix INTEGER NOT NULL,
	PRIMARY KEY (workspace_id, rel_path)
);

CREATE TABLE IF NOT EXISTS rag_chunks (
	chunk_id TEXT PRIMARY KEY,
	workspace_id TEXT NOT NULL,
	file_path TEXT NOT NULL,
	start_line INTEGER NOT NULL,
	end_line INTEGER NOT NULL,
	symbol_name TEXT NOT NULL,
	language TEXT NOT NULL,
	content TEXT NOT NULL,
	content_sha256 TEXT NOT NULL,
	embed_model TEXT NOT NULL DEFAULT '',
	vector_blob BLOB
);

CREATE INDEX IF NOT EXISTS idx_rag_chunks_ws ON rag_chunks(workspace_id);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_ws_file ON rag_chunks(workspace_id, file_path);

CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
	chunk_id UNINDEXED,
	workspace_id UNINDEXED,
	symbol_name,
	file_path,
	content,
	tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS rag_embedding_cache (
	content_sha256 TEXT NOT NULL,
	model TEXT NOT NULL,
	dim INTEGER NOT NULL,
	vector_blob BLOB NOT NULL,
	updated_at_unix INTEGER NOT NULL,
	PRIMARY KEY (content_sha256, model)
);

CREATE TABLE IF NOT EXISTS rag_workspace_state (
	workspace_id TEXT PRIMARY KEY,
	state TEXT NOT NULL DEFAULT 'IDLE',
	indexed_files INTEGER NOT NULL DEFAULT 0,
	indexed_chunks INTEGER NOT NULL DEFAULT 0,
	last_indexed_unix INTEGER NOT NULL DEFAULT 0,
	last_error TEXT NOT NULL DEFAULT ''
);
`
	if _, err := s.db.ExecContext(ctx, schema); err != nil {
		return fmt.Errorf("apply schema: %w", err)
	}
	return nil
}

func (s *Store) DB() *sql.DB {
	return s.db
}

func (s *Store) Close() error {
	if s == nil || s.db == nil {
		return nil
	}
	return s.db.Close()
}

func (s *Store) Path() string {
	return s.dbPath
}

func (s *Store) JournalMode(ctx context.Context) (string, error) {
	var mode string
	if err := s.db.QueryRowContext(ctx, "PRAGMA journal_mode;").Scan(&mode); err != nil {
		return "", err
	}
	return mode, nil
}

// RegisterWorkspace inserts or updates a canonical workspace root path.
func (s *Store) RegisterWorkspace(ctx context.Context, name, rootPath string, ragEnabled bool) (*versusv1.Workspace, error) {
	now := time.Now().Unix()
	ragInt := 0
	if ragEnabled {
		ragInt = 1
	}

	// Upsert by canonical root_path so re-registering an existing folder stays idempotent.
	var existingID string
	var createdAt int64
	err := s.db.QueryRowContext(ctx,
		`SELECT id, created_at_unix FROM workspaces WHERE root_path = ?`, rootPath,
	).Scan(&existingID, &createdAt)

	if err == nil {
		_, err = s.db.ExecContext(ctx,
			`UPDATE workspaces SET name = ?, rag_enabled = ?, updated_at_unix = ? WHERE id = ?`,
			name, ragInt, now, existingID,
		)
		if err != nil {
			return nil, fmt.Errorf("update workspace: %w", err)
		}
		return &versusv1.Workspace{
			Id:            existingID,
			Name:          name,
			RootPath:      rootPath,
			RagEnabled:    ragEnabled,
			CreatedAtUnix: createdAt,
			UpdatedAtUnix: now,
		}, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, fmt.Errorf("lookup workspace: %w", err)
	}

	id := uuid.NewString()
	_, err = s.db.ExecContext(ctx,
		`INSERT INTO workspaces (id, name, root_path, rag_enabled, created_at_unix, updated_at_unix) VALUES (?, ?, ?, ?, ?, ?)`,
		id, name, rootPath, ragInt, now, now,
	)
	if err != nil {
		return nil, fmt.Errorf("insert workspace: %w", err)
	}
	return &versusv1.Workspace{
		Id:            id,
		Name:          name,
		RootPath:      rootPath,
		RagEnabled:    ragEnabled,
		CreatedAtUnix: now,
		UpdatedAtUnix: now,
	}, nil
}

func (s *Store) GetWorkspace(ctx context.Context, id string) (*versusv1.Workspace, error) {
	var w versusv1.Workspace
	var ragInt int
	err := s.db.QueryRowContext(ctx,
		`SELECT id, name, root_path, rag_enabled, created_at_unix, updated_at_unix FROM workspaces WHERE id = ?`,
		id,
	).Scan(&w.Id, &w.Name, &w.RootPath, &ragInt, &w.CreatedAtUnix, &w.UpdatedAtUnix)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, fmt.Errorf("get workspace: %w", err)
	}
	w.RagEnabled = ragInt != 0
	return &w, nil
}

func (s *Store) ListWorkspaces(ctx context.Context) ([]*versusv1.Workspace, error) {
	rows, err := s.db.QueryContext(ctx,
		`SELECT id, name, root_path, rag_enabled, created_at_unix, updated_at_unix FROM workspaces ORDER BY updated_at_unix DESC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list workspaces: %w", err)
	}
	defer rows.Close()

	var result []*versusv1.Workspace
	for rows.Next() {
		var w versusv1.Workspace
		var ragInt int
		if err := rows.Scan(&w.Id, &w.Name, &w.RootPath, &ragInt, &w.CreatedAtUnix, &w.UpdatedAtUnix); err != nil {
			return nil, fmt.Errorf("scan workspace: %w", err)
		}
		w.RagEnabled = ragInt != 0
		result = append(result, &w)
	}
	return result, rows.Err()
}

func (s *Store) RemoveWorkspace(ctx context.Context, id string) (bool, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin remove workspace tx: %w", err)
	}
	defer func() { _ = tx.Rollback() }()

	_, _ = tx.ExecContext(ctx, `DELETE FROM rag_chunks_fts WHERE workspace_id = ?`, id)
	_, _ = tx.ExecContext(ctx, `DELETE FROM rag_chunks WHERE workspace_id = ?`, id)
	_, _ = tx.ExecContext(ctx, `DELETE FROM rag_files WHERE workspace_id = ?`, id)
	_, _ = tx.ExecContext(ctx, `DELETE FROM rag_workspace_state WHERE workspace_id = ?`, id)

	res, err := tx.ExecContext(ctx, `DELETE FROM workspaces WHERE id = ?`, id)
	if err != nil {
		return false, fmt.Errorf("delete workspace: %w", err)
	}
	affected, err := res.RowsAffected()
	if err != nil {
		return false, err
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit remove workspace tx: %w", err)
	}
	return affected > 0, nil
}

func (s *Store) RecordAuditEvent(ctx context.Context, evt *versusv1.AuditEvent) (*versusv1.AuditEvent, error) {
	if evt.Id == "" {
		evt.Id = uuid.NewString()
	}
	if evt.TimestampUnix == 0 {
		evt.TimestampUnix = time.Now().Unix()
	}
	if evt.PayloadJson == "" {
		evt.PayloadJson = "{}"
	}

	_, err := s.db.ExecContext(ctx,
		`INSERT INTO audit_events (id, timestamp_unix, workspace_id, session_id, tool_kind, target, payload_json, decision, outcome, error_message, duration_ms)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		evt.Id,
		evt.TimestampUnix,
		evt.WorkspaceId,
		evt.SessionId,
		int32(evt.ToolKind),
		evt.Target,
		evt.PayloadJson,
		int32(evt.Decision),
		evt.Outcome,
		evt.ErrorMessage,
		evt.DurationMs,
	)
	if err != nil {
		return nil, fmt.Errorf("insert audit event: %w", err)
	}
	return evt, nil
}

func (s *Store) ListAuditEvents(ctx context.Context, workspaceID, sessionID string, limit, offset int32) ([]*versusv1.AuditEvent, error) {
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	if offset < 0 {
		offset = 0
	}

	query := `SELECT id, timestamp_unix, workspace_id, session_id, tool_kind, target, payload_json, decision, outcome, error_message, duration_ms
		FROM audit_events WHERE 1=1`
	args := make([]any, 0, 4)
	if workspaceID != "" {
		query += ` AND workspace_id = ?`
		args = append(args, workspaceID)
	}
	if sessionID != "" {
		query += ` AND session_id = ?`
		args = append(args, sessionID)
	}
	query += ` ORDER BY timestamp_unix DESC, rowid DESC LIMIT ? OFFSET ?`
	args = append(args, limit, offset)

	rows, err := s.db.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list audit events: %w", err)
	}
	defer rows.Close()

	var events []*versusv1.AuditEvent
	for rows.Next() {
		var e versusv1.AuditEvent
		var toolKind, decision int32
		if err := rows.Scan(
			&e.Id,
			&e.TimestampUnix,
			&e.WorkspaceId,
			&e.SessionId,
			&toolKind,
			&e.Target,
			&e.PayloadJson,
			&decision,
			&e.Outcome,
			&e.ErrorMessage,
			&e.DurationMs,
		); err != nil {
			return nil, fmt.Errorf("scan audit event: %w", err)
		}
		e.ToolKind = versusv1.ToolKind(toolKind)
		e.Decision = versusv1.PermissionDecisionKind(decision)
		events = append(events, &e)
	}
	return events, rows.Err()
}

func (s *Store) PutEncryptedSecret(ctx context.Context, namespace, key string, ciphertext []byte, backend string) error {
	now := time.Now().Unix()
	_, err := s.db.ExecContext(ctx,
		`INSERT INTO encrypted_secrets (namespace, key, ciphertext, backend, updated_at_unix)
		 VALUES (?, ?, ?, ?, ?)
		 ON CONFLICT(namespace, key) DO UPDATE SET ciphertext = excluded.ciphertext, backend = excluded.backend, updated_at_unix = excluded.updated_at_unix`,
		namespace, key, ciphertext, backend, now,
	)
	if err != nil {
		return fmt.Errorf("upsert encrypted secret: %w", err)
	}
	return nil
}

func (s *Store) GetEncryptedSecret(ctx context.Context, namespace, key string) (ciphertext []byte, backend string, found bool, err error) {
	err = s.db.QueryRowContext(ctx,
		`SELECT ciphertext, backend FROM encrypted_secrets WHERE namespace = ? AND key = ?`,
		namespace, key,
	).Scan(&ciphertext, &backend)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, "", false, nil
	}
	if err != nil {
		return nil, "", false, fmt.Errorf("get encrypted secret: %w", err)
	}
	return ciphertext, backend, true, nil
}

func (s *Store) DeleteEncryptedSecret(ctx context.Context, namespace, key string) (bool, error) {
	res, err := s.db.ExecContext(ctx, `DELETE FROM encrypted_secrets WHERE namespace = ? AND key = ?`, namespace, key)
	if err != nil {
		return false, fmt.Errorf("delete encrypted secret: %w", err)
	}
	affected, err := res.RowsAffected()
	if err != nil {
		return false, err
	}
	return affected > 0, nil
}
