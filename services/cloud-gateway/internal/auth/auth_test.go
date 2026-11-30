package auth_test

import (
	"context"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"errors"
	"math/big"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/store"
)

func testPostgresDSN(t *testing.T) string {
	t.Helper()
	if dsn := strings.TrimSpace(os.Getenv("VERSUS_TEST_POSTGRES_DSN")); dsn != "" {
		return dsn
	}

	adminDB, err := sql.Open("pgx", "postgres://postgres@127.0.0.1:5432/postgres?sslmode=disable")
	if err == nil {
		var exists bool
		_ = adminDB.QueryRow(`SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname = 'versus_cloud')`).Scan(&exists)
		if !exists {
			_, _ = adminDB.Exec(`CREATE DATABASE versus_cloud`)
		}
		_ = adminDB.Close()
	}
	return "postgres://postgres@127.0.0.1:5432/versus_cloud?sslmode=disable"
}

type testOIDCProvider struct {
	server     *httptest.Server
	rsaPriv    *rsa.PrivateKey
	kid        string
	clientID   string
	expectedS  string
	nextSub    string
	nextEmail  string
	nextName   string
}

func startTestOIDCProvider(t *testing.T, clientID string) *testOIDCProvider {
	t.Helper()
	priv, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatalf("rsa keygen: %v", err)
	}
	p := &testOIDCProvider{
		rsaPriv:   priv,
		kid:       "test-rsa-kid-1",
		clientID:  clientID,
		nextSub:   "google-sub-1001",
		nextEmail: "alice@example.com",
		nextName:  "Alice Test",
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/jwks", func(w http.ResponseWriter, _ *http.Request) {
		nB64 := base64.RawURLEncoding.EncodeToString(p.rsaPriv.N.Bytes())
		eBig := big.NewInt(int64(p.rsaPriv.E)).Bytes()
		eB64 := base64.RawURLEncoding.EncodeToString(eBig)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"keys": []map[string]any{
				{
					"kty": "RSA",
					"use": "sig",
					"alg": "RS256",
					"kid": p.kid,
					"n":   nB64,
					"e":   eB64,
				},
			},
		})
	})

	mux.HandleFunc("/token", func(w http.ResponseWriter, r *http.Request) {
		if err := r.ParseForm(); err != nil {
			http.Error(w, "bad form", http.StatusBadRequest)
			return
		}
		if r.FormValue("client_id") != p.clientID {
			http.Error(w, "invalid client_id", http.StatusUnauthorized)
			return
		}
		verifier := r.FormValue("code_verifier")
		if len(verifier) < 43 {
			http.Error(w, "missing code_verifier", http.StatusBadRequest)
			return
		}
		sum := sha256.Sum256([]byte(verifier))
		computedChallenge := base64.RawURLEncoding.EncodeToString(sum[:])
		if p.expectedS != "" && computedChallenge != p.expectedS {
			http.Error(w, "pkce challenge mismatch", http.StatusBadRequest)
			return
		}

		now := time.Now().Unix()
		idToken := signTestRS256JWT(t, p.rsaPriv, p.kid, map[string]any{
			"iss":            "https://accounts.google.com",
			"aud":            p.clientID,
			"sub":            p.nextSub,
			"email":          p.nextEmail,
			"email_verified": true,
			"name":           p.nextName,
			"picture":        "https://example.com/avatar.png",
			"iat":            now,
			"nbf":            now,
			"exp":            now + 300,
		})
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"access_token": "mock-google-access",
			"id_token":     idToken,
			"token_type":   "Bearer",
			"expires_in":   300,
		})
	})

	p.server = httptest.NewServer(mux)
	t.Cleanup(p.server.Close)
	return p
}

func signTestRS256JWT(t *testing.T, priv *rsa.PrivateKey, kid string, claims map[string]any) string {
	t.Helper()
	hdrB, _ := json.Marshal(map[string]any{"alg": "RS256", "typ": "JWT", "kid": kid})
	claimsB, _ := json.Marshal(claims)
	signingInput := base64.RawURLEncoding.EncodeToString(hdrB) + "." + base64.RawURLEncoding.EncodeToString(claimsB)
	h := sha256.Sum256([]byte(signingInput))
	sig, err := rsa.SignPKCS1v15(rand.Reader, priv, crypto.SHA256, h[:])
	if err != nil {
		t.Fatalf("sign rs256: %v", err)
	}
	return signingInput + "." + base64.RawURLEncoding.EncodeToString(sig)
}

func TestJWTSecurityRejectsAlgNoneWrongKeyTamperAndExpiry(t *testing.T) {
	mgr, err := auth.NewJWTManager("")
	if err != nil {
		t.Fatalf("NewJWTManager: %v", err)
	}
	otherMgr, err := auth.NewJWTManager("")
	if err != nil {
		t.Fatalf("NewJWTManager 2: %v", err)
	}

	user := &versusv1.UserProfile{
		Id:    "11111111-1111-4111-8111-111111111111",
		Email: "alice@example.com",
		Role:  "user",
	}
	tok, _, err := mgr.IssueAccessToken(user, 5*time.Minute)
	if err != nil {
		t.Fatalf("IssueAccessToken: %v", err)
	}
	claims, err := mgr.VerifyAccessToken(tok)
	if err != nil {
		t.Fatalf("VerifyAccessToken valid: %v", err)
	}
	if claims.Sub != user.Id || claims.Email != user.Email {
		t.Fatalf("unexpected verified claims: %+v", claims)
	}

	// Wrong key must fail
	if _, err := otherMgr.VerifyAccessToken(tok); err == nil {
		t.Fatal("expected different Ed25519 key to reject token")
	}

	// Tampered payload must fail
	parts := strings.Split(tok, ".")
	tamperedPayload := base64.RawURLEncoding.EncodeToString([]byte(`{"iss":"versus-cloud-gateway","aud":"versus-client","sub":"admin","email":"evil@x.com","role":"admin","exp":9999999999}`))
	if _, err := mgr.VerifyAccessToken(parts[0] + "." + tamperedPayload + "." + parts[2]); err == nil {
		t.Fatal("expected tampered payload to fail signature check")
	}

	// alg:none confusion must fail
	noneHdr := base64.RawURLEncoding.EncodeToString([]byte(`{"alg":"none","typ":"JWT"}`))
	if _, err := mgr.VerifyAccessToken(noneHdr + "." + parts[1] + "."); err == nil {
		t.Fatal("expected alg:none token to be rejected")
	}
	hsHdr := base64.RawURLEncoding.EncodeToString([]byte(`{"alg":"HS256","typ":"JWT"}`))
	if _, err := mgr.VerifyAccessToken(hsHdr + "." + parts[1] + "." + parts[2]); err == nil {
		t.Fatal("expected HS256 alg-confusion token to be rejected")
	}

	// Expired token must fail
	expPayload := base64.RawURLEncoding.EncodeToString([]byte(`{"iss":"versus-cloud-gateway","aud":"versus-client","sub":"u1","email":"a@b.c","role":"user","exp":1}`))
	expTok, _, _ := mgr.IssueAccessToken(user, time.Second)
	_ = expPayload
	time.Sleep(1500 * time.Millisecond)
	if _, err := mgr.VerifyAccessToken(expTok); err == nil {
		t.Fatal("expected expired JWT to be rejected")
	}
}

func TestGooglePKCEOIDCJWKSRefreshRotationAndReplayRevocationInPostgres(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(ctx, testPostgresDSN(t))
	if err != nil {
		t.Fatalf("open PostgreSQL store: %v", err)
	}
	defer st.Close()

	// Verify zero plaintext token columns & reset test tables cleanly
	_, _ = st.DB().Exec(`TRUNCATE refresh_sessions, oauth_pkce_states, oauth_identities, chat_messages, users CASCADE`)

	const clientID = "test-google-client-id"
	oidc := startTestOIDCProvider(t, clientID)
	verifier := auth.NewGoogleOIDCVerifier(auth.OIDCConfig{
		ClientID:           clientID,
		ClientSecret:       "test-secret",
		AuthURL:            oidc.server.URL + "/auth",
		TokenURL:           oidc.server.URL + "/token",
		JWKSURL:            oidc.server.URL + "/jwks",
		DefaultRedirectURI: "https://versus.test/auth/google/callback",
	})
	jwtMgr, err := auth.NewJWTManager("")
	if err != nil {
		t.Fatalf("NewJWTManager: %v", err)
	}
	svc := auth.NewService(st, jwtMgr, verifier)

	// 1. Start OAuth PKCE flow -> check authorize URL contains S256 challenge & state stored hashed in Postgres
	authURL, state, err := svc.StartOAuthFlow(ctx, "google", "", "versusai://auth/callback")
	if err != nil {
		t.Fatalf("StartOAuthFlow: %v", err)
	}
	uParsed, err := url.Parse(authURL)
	if err != nil {
		t.Fatalf("parse authURL: %v", err)
	}
	if uParsed.Query().Get("code_challenge_method") != "S256" || uParsed.Query().Get("code_challenge") == "" {
		t.Fatalf("missing PKCE S256 challenge in authURL: %s", authURL)
	}
	oidc.expectedS = uParsed.Query().Get("code_challenge")

	// 2. Callback completes PKCE + RS256 JWKS verification + PostgreSQL upsert + token issuance
	pair1, clientCB, err := svc.HandleOAuthCallback(ctx, "google", state, "auth-code-xyz", "desktop-test")
	if err != nil {
		t.Fatalf("HandleOAuthCallback failed: %v", err)
	}
	if clientCB != "versusai://auth/callback" {
		t.Fatalf("unexpected client callback: %q", clientCB)
	}
	if pair1.GetAccessToken() == "" || pair1.GetRefreshToken() == "" || pair1.GetUser().GetEmail() != "alice@example.com" {
		t.Fatalf("unexpected token pair: %+v", pair1)
	}
	claims, err := jwtMgr.VerifyAccessToken(pair1.GetAccessToken())
	if err != nil || claims.Sub != pair1.GetUser().GetId() {
		t.Fatalf("access token verify failed: err=%v claims=%+v", err, claims)
	}

	// Verify refresh token is stored ONLY as SHA-256 hash in PostgreSQL (never plaintext)
	var rawMatchCount int
	if err := st.DB().QueryRow(`SELECT COUNT(*) FROM refresh_sessions WHERE token_sha256 = $1`, pair1.GetRefreshToken()).Scan(&rawMatchCount); err != nil {
		t.Fatal(err)
	}
	if rawMatchCount != 0 {
		t.Fatal("refresh token MUST NOT be stored in plaintext in PostgreSQL")
	}

	// 3. Reusing already-consumed OAuth state must fail
	if _, _, err := svc.HandleOAuthCallback(ctx, "google", state, "auth-code-xyz", "desktop-test"); err == nil {
		t.Fatal("expected single-use PKCE state to reject reuse")
	}

	// 4. Refresh rotation RT1 -> RT2
	pair2, err := svc.RefreshSession(ctx, pair1.GetRefreshToken())
	if err != nil {
		t.Fatalf("RefreshSession RT1 -> RT2 failed: %v", err)
	}
	if pair2.GetRefreshToken() == "" || pair2.GetRefreshToken() == pair1.GetRefreshToken() {
		t.Fatal("expected rotated refresh token to differ from RT1")
	}

	// 5. Replay attack using old RT1 MUST detect reuse and revoke the ENTIRE token family (invalidating RT2!)
	if _, err := svc.RefreshSession(ctx, pair1.GetRefreshToken()); !errors.Is(err, store.ErrRefreshTokenReplay) {
		t.Fatalf("expected ErrRefreshTokenReplay on replayed RT1, got %v", err)
	}
	if _, err := svc.RefreshSession(ctx, pair2.GetRefreshToken()); !errors.Is(err, store.ErrRefreshTokenReplay) {
		t.Fatalf("expected RT2 in same family to be revoked after replay, got %v", err)
	}
}
