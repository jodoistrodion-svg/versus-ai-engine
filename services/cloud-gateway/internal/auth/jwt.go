package auth

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
)

const (
	JWTIssuer   = "versus-cloud-gateway"
	JWTAudience = "versus-client"
	DefaultAccessTTL  = 15 * time.Minute
	DefaultRefreshTTL = 30 * 24 * time.Hour
)

type jwtHeader struct {
	Alg string `json:"alg"`
	Typ string `json:"typ"`
	Kid string `json:"kid,omitempty"`
}

type AccessClaims struct {
	Iss   string `json:"iss"`
	Aud   string `json:"aud"`
	Sub   string `json:"sub"`
	Email string `json:"email"`
	Role  string `json:"role"`
	Name  string `json:"name,omitempty"`
	Iat   int64  `json:"iat"`
	Nbf   int64  `json:"nbf"`
	Exp   int64  `json:"exp"`
	Jti   string `json:"jti"`
}

// JWTManager signs and cryptographically verifies EdDSA (Ed25519) JWT access tokens.
type JWTManager struct {
	priv ed25519.PrivateKey
	pub  ed25519.PublicKey
	kid  string
}

func NewJWTManager(seedHex string) (*JWTManager, error) {
	var priv ed25519.PrivateKey
	clean := strings.TrimSpace(seedHex)
	if clean != "" {
		seed, err := hex.DecodeString(clean)
		if err != nil {
			return nil, fmt.Errorf("invalid VERSUS_JWT_ED25519_SEED_HEX: %w", err)
		}
		switch len(seed) {
		case ed25519.SeedSize:
			priv = ed25519.NewKeyFromSeed(seed)
		case ed25519.PrivateKeySize:
			priv = ed25519.PrivateKey(seed)
		default:
			return nil, fmt.Errorf("invalid ed25519 key length %d bytes (expected 32 or 64)", len(seed))
		}
	} else {
		_, genPriv, err := ed25519.GenerateKey(rand.Reader)
		if err != nil {
			return nil, err
		}
		priv = genPriv
	}
	pub := priv.Public().(ed25519.PublicKey)
	fp := sha256.Sum256(pub)
	return &JWTManager{
		priv: priv,
		pub:  pub,
		kid:  hex.EncodeToString(fp[:8]),
	}, nil
}

func (m *JWTManager) PublicKey() ed25519.PublicKey {
	return m.pub
}

func (m *JWTManager) IssueAccessToken(user *versusv1.UserProfile, ttl time.Duration) (string, int64, error) {
	if user == nil || strings.TrimSpace(user.GetId()) == "" {
		return "", 0, errors.New("user profile with valid id is required")
	}
	if ttl <= 0 {
		ttl = DefaultAccessTTL
	}
	now := time.Now().Unix()
	exp := now + int64(ttl.Seconds())
	if exp <= now {
		exp = now + 1
	}

	hdrBytes, _ := json.Marshal(jwtHeader{
		Alg: "EdDSA",
		Typ: "JWT",
		Kid: m.kid,
	})
	claimsBytes, _ := json.Marshal(AccessClaims{
		Iss:   JWTIssuer,
		Aud:   JWTAudience,
		Sub:   user.GetId(),
		Email: user.GetEmail(),
		Role:  user.GetRole(),
		Name:  user.GetDisplayName(),
		Iat:   now,
		Nbf:   now,
		Exp:   exp,
		Jti:   uuid.NewString(),
	})

	signingInput := base64.RawURLEncoding.EncodeToString(hdrBytes) + "." + base64.RawURLEncoding.EncodeToString(claimsBytes)
	sig := ed25519.Sign(m.priv, []byte(signingInput))
	return signingInput + "." + base64.RawURLEncoding.EncodeToString(sig), exp, nil
}

func (m *JWTManager) VerifyAccessToken(rawToken string) (*AccessClaims, error) {
	parts := strings.Split(strings.TrimSpace(rawToken), ".")
	if len(parts) != 3 || parts[0] == "" || parts[1] == "" || parts[2] == "" {
		return nil, errors.New("malformed jwt structure")
	}

	hdrRaw, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil {
		return nil, fmt.Errorf("decode jwt header: %w", err)
	}
	var hdr jwtHeader
	if err := json.Unmarshal(hdrRaw, &hdr); err != nil {
		return nil, fmt.Errorf("parse jwt header: %w", err)
	}
	// Strictly reject alg:none, HS256/RS256 algorithm confusion, or anything except EdDSA.
	if hdr.Alg != "EdDSA" {
		return nil, fmt.Errorf("unsupported jwt alg %q (expected EdDSA)", hdr.Alg)
	}

	sigRaw, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil || len(sigRaw) != ed25519.SignatureSize {
		return nil, errors.New("invalid jwt signature encoding")
	}

	signingInput := parts[0] + "." + parts[1]
	if !ed25519.Verify(m.pub, []byte(signingInput), sigRaw) {
		return nil, errors.New("invalid jwt signature")
	}

	claimsRaw, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return nil, fmt.Errorf("decode jwt claims: %w", err)
	}
	var claims AccessClaims
	if err := json.Unmarshal(claimsRaw, &claims); err != nil {
		return nil, fmt.Errorf("parse jwt claims: %w", err)
	}

	now := time.Now().Unix()
	if claims.Iss != JWTIssuer {
		return nil, fmt.Errorf("invalid jwt issuer %q", claims.Iss)
	}
	if claims.Aud != JWTAudience {
		return nil, fmt.Errorf("invalid jwt audience %q", claims.Aud)
	}
	if strings.TrimSpace(claims.Sub) == "" {
		return nil, errors.New("missing jwt subject")
	}
	if claims.Exp <= now {
		return nil, errors.New("jwt expired")
	}
	if claims.Nbf > now+5 {
		return nil, errors.New("jwt not yet valid")
	}
	return &claims, nil
}
