package store

import (
	"context"
	"database/sql"
	"embed"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"sort"
	"strings"
	"time"

	"github.com/google/uuid"
	_ "github.com/jackc/pgx/v5/stdlib"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

//go:embed migrations/*.sql
var migrationsFS embed.FS

var (
	ErrNotFound            = errors.New("record not found")
	ErrQuotaExceeded       = errors.New("daily token quota exceeded")
	ErrPKCEStateInvalid    = errors.New("pkce state not found or already consumed")
	ErrPKCEStateExpired    = errors.New("pkce state expired")
	ErrRefreshTokenInvalid = errors.New("refresh token invalid")
	ErrRefreshTokenExpired = errors.New("refresh token expired")
	ErrRefreshTokenReplay  = errors.New("refresh token reuse detected; session family revoked")
	ErrUserAlreadyExists   = errors.New("account with this email or username already exists")
	ErrInvalidCredentials  = errors.New("invalid login or password")
)

type Store struct {
	db *sql.DB
}

func Open(ctx context.Context, postgresDSN string) (*Store, error) {
	dsn := strings.TrimSpace(postgresDSN)
	if !strings.HasPrefix(dsn, "postgres://") && !strings.HasPrefix(dsn, "postgresql://") {
		return nil, errors.New("strict PostgreSQL DSN required (postgres:// or postgresql://)")
	}

	db, err := sql.Open("pgx", dsn)
	if err != nil {
		return nil, fmt.Errorf("open postgres: %w", err)
	}
	db.SetMaxOpenConns(16)
	db.SetMaxIdleConns(4)
	db.SetConnMaxLifetime(30 * time.Minute)

	pingCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	if err := db.PingContext(pingCtx); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("ping postgres: %w", err)
	}

	s := &Store{db: db}
	if err := s.applyMigrations(ctx); err != nil {
		_ = db.Close()
		return nil, err
	}
	return s, nil
}

func (s *Store) Close() error {
	if s == nil || s.db == nil {
		return nil
	}
	return s.db.Close()
}

func (s *Store) DB() *sql.DB {
	return s.db
}

func (s *Store) applyMigrations(ctx context.Context) error {
	if _, err := s.db.ExecContext(ctx, `
		CREATE TABLE IF NOT EXISTS schema_migrations (
			version TEXT PRIMARY KEY,
			applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
		)
	`); err != nil {
		return fmt.Errorf("create schema_migrations: %w", err)
	}

	entries, err := fs.ReadDir(migrationsFS, "migrations")
	if err != nil {
		return fmt.Errorf("read migrations: %w", err)
	}
	var names []string
	for _, e := range entries {
		if !e.IsDir() && strings.HasSuffix(e.Name(), ".sql") {
			names = append(names, e.Name())
		}
	}
	sort.Strings(names)

	for _, name := range names {
		var already bool
		if err := s.db.QueryRowContext(ctx,
			`SELECT EXISTS(SELECT 1 FROM schema_migrations WHERE version = $1)`, name,
		).Scan(&already); err != nil {
			return fmt.Errorf("check migration %s: %w", name, err)
		}
		if already {
			continue
		}

		rawSQL, err := fs.ReadFile(migrationsFS, "migrations/"+name)
		if err != nil {
			return fmt.Errorf("read migration %s: %w", name, err)
		}

		tx, err := s.db.BeginTx(ctx, nil)
		if err != nil {
			return fmt.Errorf("begin migration %s: %w", name, err)
		}
		if _, err := tx.ExecContext(ctx, string(rawSQL)); err != nil {
			_ = tx.Rollback()
			return fmt.Errorf("exec migration %s: %w", name, err)
		}
		if _, err := tx.ExecContext(ctx, `INSERT INTO schema_migrations (version) VALUES ($1) ON CONFLICT (version) DO NOTHING`, name); err != nil {
			_ = tx.Rollback()
			return fmt.Errorf("record migration %s: %w", name, err)
		}
		if err := tx.Commit(); err != nil {
			return fmt.Errorf("commit migration %s: %w", name, err)
		}
	}
	return nil
}

func (s *Store) UpsertOAuthUser(
	ctx context.Context,
	provider, subject, email, displayName, avatarURL string,
	rawClaims map[string]any,
) (*versusv1.UserProfile, error) {
	cleanProvider := strings.ToLower(strings.TrimSpace(provider))
	cleanSubject := strings.TrimSpace(subject)
	cleanEmail := strings.ToLower(strings.TrimSpace(email))
	if cleanProvider == "" || cleanSubject == "" || cleanEmail == "" {
		return nil, errors.New("provider, subject, and email are required")
	}

	claimsJSON := []byte("{}")
	if rawClaims != nil {
		if encoded, err := json.Marshal(rawClaims); err == nil {
			claimsJSON = encoded
		}
	}

	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer func() { _ = tx.Rollback() }()

	var userID string
	err = tx.QueryRowContext(ctx,
		`SELECT user_id::text FROM oauth_identities WHERE provider = $1 AND provider_subject = $2`,
		cleanProvider, cleanSubject,
	).Scan(&userID)
	if errors.Is(err, sql.ErrNoRows) {
		err = tx.QueryRowContext(ctx,
			`SELECT id::text FROM users WHERE LOWER(email) = $1`, cleanEmail,
		).Scan(&userID)
		if errors.Is(err, sql.ErrNoRows) {
			userID = uuid.NewString()
			_, err = tx.ExecContext(ctx, `
				INSERT INTO users (id, email, display_name, avatar_url, role)
				VALUES ($1::uuid, $2, $3, $4, 'user')
			`, userID, cleanEmail, strings.TrimSpace(displayName), strings.TrimSpace(avatarURL))
			if err != nil {
				return nil, fmt.Errorf("insert user: %w", err)
			}
		} else if err != nil {
			return nil, fmt.Errorf("lookup user by email: %w", err)
		}
	} else if err != nil {
		return nil, fmt.Errorf("lookup oauth identity: %w", err)
	}

	if _, err := tx.ExecContext(ctx, `
		UPDATE users
		SET email = $2,
			display_name = CASE WHEN $3 <> '' THEN $3 ELSE display_name END,
			avatar_url = CASE WHEN $4 <> '' THEN $4 ELSE avatar_url END,
			updated_at = NOW()
		WHERE id = $1::uuid
	`, userID, cleanEmail, strings.TrimSpace(displayName), strings.TrimSpace(avatarURL)); err != nil {
		return nil, fmt.Errorf("update user profile: %w", err)
	}

	if _, err := tx.ExecContext(ctx, `
		INSERT INTO oauth_identities (provider, provider_subject, user_id, email, raw_claims_json, updated_at)
		VALUES ($1, $2, $3::uuid, $4, $5::jsonb, NOW())
		ON CONFLICT (provider, provider_subject) DO UPDATE SET
			user_id = EXCLUDED.user_id,
			email = EXCLUDED.email,
			raw_claims_json = EXCLUDED.raw_claims_json,
			updated_at = NOW()
	`, cleanProvider, cleanSubject, userID, cleanEmail, string(claimsJSON)); err != nil {
		return nil, fmt.Errorf("upsert oauth identity: %w", err)
	}

	var u versusv1.UserProfile
	if err := tx.QueryRowContext(ctx, `
		SELECT id::text, email, display_name, avatar_url, role, daily_token_quota, daily_tokens_used
		FROM users WHERE id = $1::uuid
	`, userID).Scan(
		&u.Id, &u.Email, &u.DisplayName, &u.AvatarUrl, &u.Role, &u.DailyTokenQuota, &u.DailyTokensUsed,
	); err != nil {
		return nil, fmt.Errorf("reload user profile: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return nil, fmt.Errorf("commit oauth upsert: %w", err)
	}
	return &u, nil
}

func (s *Store) GetUserByID(ctx context.Context, userID string) (*versusv1.UserProfile, error) {
	var u versusv1.UserProfile
	err := s.db.QueryRowContext(ctx, `
		SELECT id::text, email, display_name, avatar_url, role, daily_token_quota, daily_tokens_used
		FROM users WHERE id = $1::uuid
	`, strings.TrimSpace(userID)).Scan(
		&u.Id, &u.Email, &u.DisplayName, &u.AvatarUrl, &u.Role, &u.DailyTokenQuota, &u.DailyTokensUsed,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	return &u, nil
}

func (s *Store) ConsumeTokenQuota(ctx context.Context, userID string, tokens int64) error {
	if tokens < 0 {
		tokens = 0
	}
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()

	if _, err := tx.ExecContext(ctx, `
		UPDATE users
		SET daily_tokens_used = 0,
			quota_reset_at = NOW() + INTERVAL '24 hours'
		WHERE id = $1::uuid AND quota_reset_at <= NOW()
	`, userID); err != nil {
		return err
	}

	var quota, used int64
	if err := tx.QueryRowContext(ctx, `
		SELECT daily_token_quota, daily_tokens_used
		FROM users WHERE id = $1::uuid FOR UPDATE
	`, userID).Scan(&quota, &used); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return err
	}

	if quota > 0 && used+tokens > quota {
		return ErrQuotaExceeded
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE users SET daily_tokens_used = daily_tokens_used + $2, updated_at = NOW()
		WHERE id = $1::uuid
	`, userID, tokens); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) SavePKCEState(ctx context.Context, stateHash, provider, codeVerifier, redirectURI, clientCallback string, expiresAt time.Time) error {
	_, _ = s.db.ExecContext(ctx, `DELETE FROM oauth_pkce_states WHERE expires_at <= NOW()`)
	_, err := s.db.ExecContext(ctx, `
		INSERT INTO oauth_pkce_states (state_hash, provider, code_verifier, redirect_uri, client_callback, expires_at)
		VALUES ($1, $2, $3, $4, $5, $6)
		ON CONFLICT (state_hash) DO UPDATE SET
			provider = EXCLUDED.provider,
			code_verifier = EXCLUDED.code_verifier,
			redirect_uri = EXCLUDED.redirect_uri,
			client_callback = EXCLUDED.client_callback,
			expires_at = EXCLUDED.expires_at
	`, stateHash, provider, codeVerifier, redirectURI, clientCallback, expiresAt)
	return err
}

func (s *Store) ConsumePKCEState(ctx context.Context, stateHash string) (provider, codeVerifier, redirectURI, clientCallback string, err error) {
	var expiresAt time.Time
	qErr := s.db.QueryRowContext(ctx, `
		DELETE FROM oauth_pkce_states
		WHERE state_hash = $1
		RETURNING provider, code_verifier, redirect_uri, client_callback, expires_at
	`, stateHash).Scan(&provider, &codeVerifier, &redirectURI, &clientCallback, &expiresAt)
	if errors.Is(qErr, sql.ErrNoRows) {
		return "", "", "", "", ErrPKCEStateInvalid
	}
	if qErr != nil {
		return "", "", "", "", qErr
	}
	if !expiresAt.After(time.Now()) {
		return "", "", "", "", ErrPKCEStateExpired
	}
	return provider, codeVerifier, redirectURI, clientCallback, nil
}

func (s *Store) CreateRefreshSession(ctx context.Context, userID, familyID, tokenSHA256, deviceName string, expiresAt time.Time) (string, error) {
	id := uuid.NewString()
	_, err := s.db.ExecContext(ctx, `
		INSERT INTO refresh_sessions (id, user_id, family_id, token_sha256, device_name, expires_at)
		VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6)
	`, id, userID, familyID, tokenSHA256, strings.TrimSpace(deviceName), expiresAt)
	if err != nil {
		return "", fmt.Errorf("insert refresh session: %w", err)
	}
	return id, nil
}

func (s *Store) RotateRefreshSession(
	ctx context.Context,
	oldTokenSHA256, newTokenSHA256 string,
	newExpiresAt time.Time,
) (*versusv1.UserProfile, string, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, "", err
	}
	defer func() { _ = tx.Rollback() }()

	var (
		sessionID string
		userID    string
		familyID  string
		revokedAt sql.NullTime
		expiresAt time.Time
		device    string
	)
	err = tx.QueryRowContext(ctx, `
		SELECT id::text, user_id::text, family_id::text, revoked_at, expires_at, device_name
		FROM refresh_sessions
		WHERE token_sha256 = $1
		FOR UPDATE
	`, oldTokenSHA256).Scan(&sessionID, &userID, &familyID, &revokedAt, &expiresAt, &device)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, "", ErrRefreshTokenInvalid
	}
	if err != nil {
		return nil, "", fmt.Errorf("query refresh session: %w", err)
	}

	// Token replay detection: revoke EVERY active session sharing the family_id!
	if revokedAt.Valid {
		_, _ = tx.ExecContext(ctx, `
			UPDATE refresh_sessions
			SET revoked_at = NOW(),
				revoke_reason = 'replay_detected'
			WHERE family_id = $1::uuid AND revoked_at IS NULL
		`, familyID)
		if cErr := tx.Commit(); cErr != nil {
			return nil, "", cErr
		}
		return nil, "", ErrRefreshTokenReplay
	}

	if !expiresAt.After(time.Now()) {
		_, _ = tx.ExecContext(ctx, `
			UPDATE refresh_sessions
			SET revoked_at = NOW(),
				revoke_reason = 'expired'
			WHERE id = $1::uuid AND revoked_at IS NULL
		`, sessionID)
		_ = tx.Commit()
		return nil, "", ErrRefreshTokenExpired
	}

	newID := uuid.NewString()
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO refresh_sessions (id, user_id, family_id, token_sha256, device_name, expires_at)
		VALUES ($1::uuid, $2::uuid, $3::uuid, $4, $5, $6)
	`, newID, userID, familyID, newTokenSHA256, device, newExpiresAt); err != nil {
		return nil, "", fmt.Errorf("insert rotated refresh session: %w", err)
	}

	if _, err := tx.ExecContext(ctx, `
		UPDATE refresh_sessions
		SET revoked_at = NOW(),
			revoke_reason = 'rotated',
			replaced_by_id = $2::uuid
		WHERE id = $1::uuid
	`, sessionID, newID); err != nil {
		return nil, "", fmt.Errorf("mark old refresh session rotated: %w", err)
	}

	var u versusv1.UserProfile
	if err := tx.QueryRowContext(ctx, `
		SELECT id::text, email, display_name, avatar_url, role, daily_token_quota, daily_tokens_used
		FROM users WHERE id = $1::uuid
	`, userID).Scan(
		&u.Id, &u.Email, &u.DisplayName, &u.AvatarUrl, &u.Role, &u.DailyTokenQuota, &u.DailyTokensUsed,
	); err != nil {
		return nil, "", fmt.Errorf("load user for refresh: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return nil, "", fmt.Errorf("commit refresh rotation: %w", err)
	}
	return &u, familyID, nil
}

func (s *Store) RevokeRefreshToken(ctx context.Context, userID, tokenSHA256 string, revokeAll bool) (bool, error) {
	if revokeAll {
		res, err := s.db.ExecContext(ctx, `
			UPDATE refresh_sessions
			SET revoked_at = NOW(), revoke_reason = 'logout_all'
			WHERE user_id = $1::uuid AND revoked_at IS NULL
		`, userID)
		if err != nil {
			return false, err
		}
		n, _ := res.RowsAffected()
		return n > 0, nil
	}
	if strings.TrimSpace(tokenSHA256) == "" {
		return false, nil
	}
	res, err := s.db.ExecContext(ctx, `
		UPDATE refresh_sessions
		SET revoked_at = NOW(), revoke_reason = 'logout'
		WHERE user_id = $1::uuid AND token_sha256 = $2 AND revoked_at IS NULL
	`, userID, tokenSHA256)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *Store) SyncMessages(
	ctx context.Context,
	userID, sessionID string,
	sinceUnix int64,
	push []*versusv1.SyncMessageRecord,
) ([]*versusv1.SyncMessageRecord, error) {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer func() { _ = tx.Rollback() }()

	for _, m := range push {
		if m == nil || strings.TrimSpace(m.GetId()) == "" {
			continue
		}
		sess := strings.TrimSpace(m.GetSessionId())
		if sess == "" {
			sess = strings.TrimSpace(sessionID)
		}
		if sess == "" {
			sess = "default"
		}
		ts := m.GetCreatedAtUnix()
		if ts <= 0 {
			ts = time.Now().Unix()
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO chat_messages (id, user_id, session_id, role, content, model, created_at_unix)
			VALUES ($1, $2::uuid, $3, $4, $5, $6, $7)
			ON CONFLICT (user_id, id) DO UPDATE SET
				content = EXCLUDED.content,
				model = EXCLUDED.model
		`, strings.TrimSpace(m.GetId()), userID, sess, strings.TrimSpace(m.GetRole()), m.GetContent(), strings.TrimSpace(m.GetModel()), ts); err != nil {
			return nil, fmt.Errorf("upsert chat message: %w", err)
		}
	}

	cleanSess := strings.TrimSpace(sessionID)
	rows, err := tx.QueryContext(ctx, `
		SELECT id, session_id, role, content, model, created_at_unix
		FROM chat_messages
		WHERE user_id = $1::uuid
		  AND ($2 = '' OR session_id = $2)
		  AND created_at_unix >= $3
		ORDER BY created_at_unix ASC, id ASC
		LIMIT 500
	`, userID, cleanSess, sinceUnix)
	if err != nil {
		return nil, fmt.Errorf("query chat messages: %w", err)
	}
	var out []*versusv1.SyncMessageRecord
	for rows.Next() {
		var rec versusv1.SyncMessageRecord
		if scanErr := rows.Scan(&rec.Id, &rec.SessionId, &rec.Role, &rec.Content, &rec.Model, &rec.CreatedAtUnix); scanErr == nil {
			out = append(out, &rec)
		}
	}
	_ = rows.Close()

	if err := tx.Commit(); err != nil {
		return nil, err
	}
	return out, nil
}

func (s *Store) CreatePasswordUser(ctx context.Context, username, email, passwordHash string) (*versusv1.UserProfile, error) {
	cleanUser := strings.TrimSpace(username)
	cleanEmail := strings.ToLower(strings.TrimSpace(email))
	if cleanUser == "" || cleanEmail == "" || strings.TrimSpace(passwordHash) == "" {
		return nil, errors.New("username, email, and password hash are required")
	}

	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer func() { _ = tx.Rollback() }()

	var exists bool
	if err := tx.QueryRowContext(ctx, `
		SELECT EXISTS(
			SELECT 1 FROM users
			WHERE LOWER(email) = $1 OR (username IS NOT NULL AND LOWER(username) = LOWER($2))
		)
	`, cleanEmail, cleanUser).Scan(&exists); err != nil {
		return nil, err
	}
	if exists {
		return nil, ErrUserAlreadyExists
	}

	userID := uuid.NewString()
	var u versusv1.UserProfile
	if err := tx.QueryRowContext(ctx, `
		INSERT INTO users (id, username, email, display_name, password_hash, role)
		VALUES ($1::uuid, $2, $3, $2, $4, 'user')
		RETURNING id::text, email, display_name, avatar_url, role, daily_token_quota, daily_tokens_used
	`, userID, cleanUser, cleanEmail, passwordHash).Scan(
		&u.Id, &u.Email, &u.DisplayName, &u.AvatarUrl, &u.Role, &u.DailyTokenQuota, &u.DailyTokensUsed,
	); err != nil {
		return nil, err
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	return &u, nil
}

func (s *Store) GetPasswordAuthByLogin(ctx context.Context, loginOrEmail string) (*versusv1.UserProfile, string, error) {
	clean := strings.TrimSpace(loginOrEmail)
	if clean == "" {
		return nil, "", ErrInvalidCredentials
	}
	var u versusv1.UserProfile
	var passwordHash string
	err := s.db.QueryRowContext(ctx, `
		SELECT id::text, email, display_name, avatar_url, role, daily_token_quota, daily_tokens_used, password_hash
		FROM users
		WHERE LOWER(email) = LOWER($1) OR (username IS NOT NULL AND LOWER(username) = LOWER($1))
		LIMIT 1
	`, clean).Scan(
		&u.Id, &u.Email, &u.DisplayName, &u.AvatarUrl, &u.Role, &u.DailyTokenQuota, &u.DailyTokensUsed, &passwordHash,
	)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, "", ErrInvalidCredentials
	}
	if err != nil {
		return nil, "", err
	}
	return &u, passwordHash, nil
}
