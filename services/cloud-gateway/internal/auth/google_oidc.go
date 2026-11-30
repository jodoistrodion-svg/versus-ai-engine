package auth

import (
	"context"
	"crypto"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math/big"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	DefaultGoogleAuthURL  = "https://accounts.google.com/o/oauth2/v2/auth"
	DefaultGoogleTokenURL = "https://oauth2.googleapis.com/token"
	DefaultGoogleJWKSURL  = "https://www.googleapis.com/oauth2/v3/certs"
)

type OIDCConfig struct {
	ClientID           string
	ClientSecret       string
	AuthURL            string
	TokenURL           string
	JWKSURL            string
	DefaultRedirectURI string
	AllowedIssuers     []string
}

type OIDCIdentity struct {
	Provider    string
	Subject     string
	Email       string
	DisplayName string
	AvatarURL   string
	RawClaims   map[string]any
}

type cachedJWKS struct {
	keys      map[string]*rsa.PublicKey
	fetchedAt time.Time
}

type GoogleOIDCVerifier struct {
	cfg        OIDCConfig
	httpClient *http.Client

	mu   sync.Mutex
	jwks cachedJWKS
}

func NewGoogleOIDCVerifier(cfg OIDCConfig) *GoogleOIDCVerifier {
	if strings.TrimSpace(cfg.AuthURL) == "" {
		cfg.AuthURL = DefaultGoogleAuthURL
	}
	if strings.TrimSpace(cfg.TokenURL) == "" {
		cfg.TokenURL = DefaultGoogleTokenURL
	}
	if strings.TrimSpace(cfg.JWKSURL) == "" {
		cfg.JWKSURL = DefaultGoogleJWKSURL
	}
	if len(cfg.AllowedIssuers) == 0 {
		cfg.AllowedIssuers = []string{"https://accounts.google.com", "accounts.google.com"}
	}
	return &GoogleOIDCVerifier{
		cfg: cfg,
		httpClient: &http.Client{
			Timeout: 10 * time.Second,
		},
		jwks: cachedJWKS{keys: make(map[string]*rsa.PublicKey)},
	}
}

func (v *GoogleOIDCVerifier) BuildAuthorizeURL(state, codeChallenge, redirectURI string) (string, error) {
	if strings.TrimSpace(v.cfg.ClientID) == "" {
		return "", errors.New("GOOGLE_CLIENT_ID is not configured")
	}
	redir := strings.TrimSpace(redirectURI)
	if redir == "" {
		redir = strings.TrimSpace(v.cfg.DefaultRedirectURI)
	}
	if redir == "" {
		return "", errors.New("redirect_uri is required (set GOOGLE_REDIRECT_URI or pass redirect_uri)")
	}
	u, err := url.Parse(v.cfg.AuthURL)
	if err != nil {
		return "", err
	}
	qp := u.Query()
	qp.Set("client_id", strings.TrimSpace(v.cfg.ClientID))
	qp.Set("redirect_uri", redir)
	qp.Set("response_type", "code")
	qp.Set("scope", "openid email profile")
	qp.Set("state", state)
	qp.Set("code_challenge", codeChallenge)
	qp.Set("code_challenge_method", "S256")
	qp.Set("access_type", "offline")
	qp.Set("prompt", "consent")
	u.RawQuery = qp.Encode()
	return u.String(), nil
}

func GeneratePKCEAndState() (state, stateHash, codeVerifier, codeChallenge string, err error) {
	stateBytes := make([]byte, 24)
	if _, err = rand.Read(stateBytes); err != nil {
		return "", "", "", "", err
	}
	verBytes := make([]byte, 32)
	if _, err = rand.Read(verBytes); err != nil {
		return "", "", "", "", err
	}
	state = base64.RawURLEncoding.EncodeToString(stateBytes)
	stateHash = HashTokenSHA256(state)
	codeVerifier = base64.RawURLEncoding.EncodeToString(verBytes)
	sum := sha256.Sum256([]byte(codeVerifier))
	codeChallenge = base64.RawURLEncoding.EncodeToString(sum[:])
	return state, stateHash, codeVerifier, codeChallenge, nil
}

func HashTokenSHA256(raw string) string {
	sum := sha256.Sum256([]byte(raw))
	return base64.RawURLEncoding.EncodeToString(sum[:])
}

func GenerateOpaqueToken() (string, error) {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(b), nil
}

func (v *GoogleOIDCVerifier) ExchangeAndVerify(ctx context.Context, code, codeVerifier, redirectURI string) (*OIDCIdentity, error) {
	cleanCode := strings.TrimSpace(code)
	cleanVerifier := strings.TrimSpace(codeVerifier)
	if cleanCode == "" {
		return nil, errors.New("authorization code is required")
	}
	if len(cleanVerifier) < 43 || len(cleanVerifier) > 128 {
		return nil, errors.New("pkce code_verifier must be 43..128 chars")
	}
	if strings.TrimSpace(v.cfg.ClientID) == "" {
		return nil, errors.New("GOOGLE_CLIENT_ID is not configured")
	}
	redir := strings.TrimSpace(redirectURI)
	if redir == "" {
		redir = strings.TrimSpace(v.cfg.DefaultRedirectURI)
	}
	if redir == "" {
		return nil, errors.New("redirect_uri is required")
	}

	form := url.Values{}
	form.Set("grant_type", "authorization_code")
	form.Set("code", cleanCode)
	form.Set("client_id", strings.TrimSpace(v.cfg.ClientID))
	if strings.TrimSpace(v.cfg.ClientSecret) != "" {
		form.Set("client_secret", strings.TrimSpace(v.cfg.ClientSecret))
	}
	form.Set("redirect_uri", redir)
	form.Set("code_verifier", cleanVerifier)

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, v.cfg.TokenURL, strings.NewReader(form.Encode()))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Accept", "application/json")

	resp, err := v.httpClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("oauth token exchange request failed: %w", err)
	}
	defer resp.Body.Close()

	bodyBytes, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return nil, err
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("oauth token exchange HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(bodyBytes)))
	}

	var tokenPayload struct {
		IDToken     string `json:"id_token"`
		AccessToken string `json:"access_token"`
		Error       string `json:"error"`
	}
	if err := json.Unmarshal(bodyBytes, &tokenPayload); err != nil {
		return nil, fmt.Errorf("decode token response: %w", err)
	}
	if strings.TrimSpace(tokenPayload.IDToken) == "" {
		return nil, errors.New("oauth token response missing id_token")
	}

	return v.VerifyIDToken(ctx, tokenPayload.IDToken)
}

func (v *GoogleOIDCVerifier) VerifyIDToken(ctx context.Context, rawIDToken string) (*OIDCIdentity, error) {
	parts := strings.Split(strings.TrimSpace(rawIDToken), ".")
	if len(parts) != 3 || parts[0] == "" || parts[1] == "" || parts[2] == "" {
		return nil, errors.New("malformed id_token jwt")
	}

	hdrBytes, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil {
		return nil, fmt.Errorf("decode id_token header: %w", err)
	}
	var hdr struct {
		Alg string `json:"alg"`
		Kid string `json:"kid"`
	}
	if err := json.Unmarshal(hdrBytes, &hdr); err != nil {
		return nil, fmt.Errorf("parse id_token header: %w", err)
	}
	if hdr.Alg != "RS256" {
		return nil, fmt.Errorf("rejected id_token alg %q (expected RS256)", hdr.Alg)
	}
	if strings.TrimSpace(hdr.Kid) == "" {
		return nil, errors.New("id_token header missing kid")
	}

	pubKey, err := v.resolveJWK(ctx, hdr.Kid)
	if err != nil {
		return nil, err
	}

	sigBytes, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return nil, errors.New("invalid id_token signature encoding")
	}
	digest := sha256.Sum256([]byte(parts[0] + "." + parts[1]))
	if err := rsa.VerifyPKCS1v15(pubKey, crypto.SHA256, digest[:], sigBytes); err != nil {
		return nil, fmt.Errorf("id_token cryptographic RS256 verification failed: %w", err)
	}

	claimsBytes, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return nil, fmt.Errorf("decode id_token claims: %w", err)
	}
	var rawMap map[string]any
	if err := json.Unmarshal(claimsBytes, &rawMap); err != nil {
		return nil, fmt.Errorf("parse id_token claims map: %w", err)
	}

	var claims struct {
		Iss           string `json:"iss"`
		Sub           string `json:"sub"`
		Email         string `json:"email"`
		EmailVerified *bool  `json:"email_verified"`
		Name          string `json:"name"`
		Picture       string `json:"picture"`
		Aud           any    `json:"aud"`
		Exp           int64  `json:"exp"`
		Nbf           int64  `json:"nbf"`
	}
	if err := json.Unmarshal(claimsBytes, &claims); err != nil {
		return nil, fmt.Errorf("parse id_token standard claims: %w", err)
	}

	if !v.isAllowedIssuer(claims.Iss) {
		return nil, fmt.Errorf("invalid id_token issuer %q", claims.Iss)
	}
	if !audienceMatches(claims.Aud, strings.TrimSpace(v.cfg.ClientID)) {
		return nil, errors.New("id_token audience mismatch")
	}
	now := time.Now().Unix()
	if claims.Exp <= now {
		return nil, errors.New("id_token expired")
	}
	if claims.Nbf > now+5 {
		return nil, errors.New("id_token not yet valid")
	}
	if strings.TrimSpace(claims.Sub) == "" || strings.TrimSpace(claims.Email) == "" {
		return nil, errors.New("id_token missing sub or email")
	}
	if claims.EmailVerified != nil && !*claims.EmailVerified {
		return nil, errors.New("google account email is not verified")
	}

	return &OIDCIdentity{
		Provider:    "google",
		Subject:     strings.TrimSpace(claims.Sub),
		Email:       strings.ToLower(strings.TrimSpace(claims.Email)),
		DisplayName: strings.TrimSpace(claims.Name),
		AvatarURL:   strings.TrimSpace(claims.Picture),
		RawClaims:   rawMap,
	}, nil
}

func (v *GoogleOIDCVerifier) resolveJWK(ctx context.Context, kid string) (*rsa.PublicKey, error) {
	v.mu.Lock()
	if key, ok := v.jwks.keys[kid]; ok && time.Since(v.jwks.fetchedAt) < 10*time.Minute {
		v.mu.Unlock()
		return key, nil
	}
	v.mu.Unlock()

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, v.cfg.JWKSURL, nil)
	if err != nil {
		return nil, err
	}
	resp, err := v.httpClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("fetch JWKS failed: %w", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("fetch JWKS HTTP %d", resp.StatusCode)
	}
	var body struct {
		Keys []struct {
			Kty string `json:"kty"`
			Kid string `json:"kid"`
			N   string `json:"n"`
			E   string `json:"e"`
		} `json:"keys"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&body); err != nil {
		return nil, fmt.Errorf("decode JWKS: %w", err)
	}

	parsed := make(map[string]*rsa.PublicKey)
	for _, jwk := range body.Keys {
		if jwk.Kty != "RSA" || jwk.Kid == "" || jwk.N == "" || jwk.E == "" {
			continue
		}
		nBytes, err := base64.RawURLEncoding.DecodeString(jwk.N)
		if err != nil {
			continue
		}
		eBytes, err := base64.RawURLEncoding.DecodeString(jwk.E)
		if err != nil {
			continue
		}
		n := new(big.Int).SetBytes(nBytes)
		var e int
		for _, b := range eBytes {
			e = e<<8 + int(b)
		}
		if e <= 1 {
			continue
		}
		parsed[jwk.Kid] = &rsa.PublicKey{N: n, E: e}
	}

	v.mu.Lock()
	v.jwks = cachedJWKS{keys: parsed, fetchedAt: time.Now()}
	v.mu.Unlock()

	key, ok := parsed[kid]
	if !ok {
		return nil, fmt.Errorf("signing key kid %q not found in JWKS", kid)
	}
	return key, nil
}

func (v *GoogleOIDCVerifier) isAllowedIssuer(iss string) bool {
	for _, allowed := range v.cfg.AllowedIssuers {
		if iss == allowed {
			return true
		}
	}
	return false
}

func audienceMatches(audAny any, expectedClientID string) bool {
	if expectedClientID == "" {
		return false
	}
	switch val := audAny.(type) {
	case string:
		return val == expectedClientID
	case []any:
		for _, item := range val {
			if s, ok := item.(string); ok && s == expectedClientID {
				return true
			}
		}
	}
	return false
}
