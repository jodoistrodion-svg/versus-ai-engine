package auth

import (
	"context"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/store"
)

type Service struct {
	store      *store.Store
	jwt        *JWTManager
	google     *GoogleOIDCVerifier
	accessTTL  time.Duration
	refreshTTL time.Duration
}

func NewService(st *store.Store, jwtMgr *JWTManager, googleVerifier *GoogleOIDCVerifier) *Service {
	return &Service{
		store:      st,
		jwt:        jwtMgr,
		google:     googleVerifier,
		accessTTL:  DefaultAccessTTL,
		refreshTTL: DefaultRefreshTTL,
	}
}

func (s *Service) JWT() *JWTManager {
	return s.jwt
}

func (s *Service) Store() *store.Store {
	return s.store
}

func (s *Service) StartOAuthFlow(ctx context.Context, provider, redirectURI, clientCallback string) (authorizeURL, state string, err error) {
	if !strings.EqualFold(strings.TrimSpace(provider), "google") {
		return "", "", fmt.Errorf("unsupported oauth provider %q", provider)
	}
	state, stateHash, codeVerifier, codeChallenge, err := GeneratePKCEAndState()
	if err != nil {
		return "", "", err
	}
	redir := strings.TrimSpace(redirectURI)
	if redir == "" && s.google != nil {
		redir = strings.TrimSpace(s.google.cfg.DefaultRedirectURI)
	}
	if err := s.store.SavePKCEState(
		ctx,
		stateHash,
		"google",
		codeVerifier,
		redir,
		strings.TrimSpace(clientCallback),
		time.Now().Add(10*time.Minute),
	); err != nil {
		return "", "", err
	}
	authorizeURL, err = s.google.BuildAuthorizeURL(state, codeChallenge, redir)
	if err != nil {
		return "", "", err
	}
	return authorizeURL, state, nil
}

func (s *Service) HandleOAuthCallback(ctx context.Context, provider, state, code, deviceName string) (*versusv1.AuthTokenPair, string, error) {
	if !strings.EqualFold(strings.TrimSpace(provider), "google") {
		return nil, "", fmt.Errorf("unsupported oauth provider %q", provider)
	}
	if strings.TrimSpace(state) == "" || strings.TrimSpace(code) == "" {
		return nil, "", errors.New("state and code are required")
	}
	stateProvider, codeVerifier, redirectURI, clientCallback, err := s.store.ConsumePKCEState(ctx, HashTokenSHA256(strings.TrimSpace(state)))
	if err != nil {
		return nil, "", err
	}
	if stateProvider != "google" {
		return nil, "", errors.New("oauth state provider mismatch")
	}

	ident, err := s.google.ExchangeAndVerify(ctx, code, codeVerifier, redirectURI)
	if err != nil {
		return nil, "", err
	}
	user, err := s.store.UpsertOAuthUser(ctx, ident.Provider, ident.Subject, ident.Email, ident.DisplayName, ident.AvatarURL, ident.RawClaims)
	if err != nil {
		return nil, "", err
	}
	pair, err := s.IssueTokenPairForUser(ctx, user, deviceName)
	if err != nil {
		return nil, "", err
	}
	return pair, clientCallback, nil
}

func (s *Service) ExchangeOAuthCode(ctx context.Context, req *versusv1.ExchangeOAuthCodeRequest) (*versusv1.AuthTokenPair, error) {
	if !strings.EqualFold(strings.TrimSpace(req.GetProvider()), "google") {
		return nil, fmt.Errorf("unsupported oauth provider %q", req.GetProvider())
	}
	ident, err := s.google.ExchangeAndVerify(ctx, req.GetCode(), req.GetCodeVerifier(), req.GetRedirectUri())
	if err != nil {
		return nil, err
	}
	user, err := s.store.UpsertOAuthUser(ctx, ident.Provider, ident.Subject, ident.Email, ident.DisplayName, ident.AvatarURL, ident.RawClaims)
	if err != nil {
		return nil, err
	}
	return s.IssueTokenPairForUser(ctx, user, req.GetDeviceName())
}

func (s *Service) IssueTokenPairForUser(ctx context.Context, user *versusv1.UserProfile, deviceName string) (*versusv1.AuthTokenPair, error) {
	accessToken, accessExp, err := s.jwt.IssueAccessToken(user, s.accessTTL)
	if err != nil {
		return nil, err
	}
	refreshRaw, err := GenerateOpaqueToken()
	if err != nil {
		return nil, err
	}
	refreshExp := time.Now().Add(s.refreshTTL)
	familyID := uuid.NewString()
	if _, err := s.store.CreateRefreshSession(ctx, user.GetId(), familyID, HashTokenSHA256(refreshRaw), deviceName, refreshExp); err != nil {
		return nil, err
	}
	return &versusv1.AuthTokenPair{
		AccessToken:          accessToken,
		RefreshToken:         refreshRaw,
		AccessExpiresAtUnix:  accessExp,
		RefreshExpiresAtUnix: refreshExp.Unix(),
		User:                 user,
	}, nil
}

func (s *Service) RefreshSession(ctx context.Context, rawRefreshToken string) (*versusv1.AuthTokenPair, error) {
	cleanOld := strings.TrimSpace(rawRefreshToken)
	if cleanOld == "" {
		return nil, store.ErrRefreshTokenInvalid
	}
	newRefreshRaw, err := GenerateOpaqueToken()
	if err != nil {
		return nil, err
	}
	newExp := time.Now().Add(s.refreshTTL)
	user, _, err := s.store.RotateRefreshSession(ctx, HashTokenSHA256(cleanOld), HashTokenSHA256(newRefreshRaw), newExp)
	if err != nil {
		return nil, err
	}
	accessToken, accessExp, err := s.jwt.IssueAccessToken(user, s.accessTTL)
	if err != nil {
		return nil, err
	}
	return &versusv1.AuthTokenPair{
		AccessToken:          accessToken,
		RefreshToken:         newRefreshRaw,
		AccessExpiresAtUnix:  accessExp,
		RefreshExpiresAtUnix: newExp.Unix(),
		User:                 user,
	}, nil
}

func (s *Service) RevokeSession(ctx context.Context, userID, rawRefreshToken string, revokeAll bool) (bool, error) {
	hash := ""
	if strings.TrimSpace(rawRefreshToken) != "" {
		hash = HashTokenSHA256(strings.TrimSpace(rawRefreshToken))
	}
	return s.store.RevokeRefreshToken(ctx, userID, hash, revokeAll)
}

const pbkdf2Iterations = 120000

func hashPasswordPBKDF2(password string) (string, error) {
	salt := make([]byte, 16)
	if _, err := rand.Read(salt); err != nil {
		return "", err
	}
	dk, err := pbkdf2.Key(sha256.New, password, salt, pbkdf2Iterations, 32)
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("pbkdf2_sha256$%d$%s$%s",
		pbkdf2Iterations,
		base64.RawStdEncoding.EncodeToString(salt),
		base64.RawStdEncoding.EncodeToString(dk),
	), nil
}

func verifyPasswordPBKDF2(password, stored string) bool {
	parts := strings.Split(stored, "$")
	if len(parts) != 4 || parts[0] != "pbkdf2_sha256" {
		return false
	}
	salt, err := base64.RawStdEncoding.DecodeString(parts[2])
	if err != nil {
		return false
	}
	expected, err := base64.RawStdEncoding.DecodeString(parts[3])
	if err != nil {
		return false
	}
	dk, err := pbkdf2.Key(sha256.New, password, salt, pbkdf2Iterations, len(expected))
	if err != nil {
		return false
	}
	return subtle.ConstantTimeCompare(dk, expected) == 1
}

func (s *Service) RegisterPassword(ctx context.Context, username, email, password, deviceName string) (*versusv1.AuthTokenPair, error) {
	if len(password) < 6 {
		return nil, errors.New("password must be at least 6 characters")
	}
	pwHash, err := hashPasswordPBKDF2(password)
	if err != nil {
		return nil, err
	}
	user, err := s.store.CreatePasswordUser(ctx, username, email, pwHash)
	if err != nil {
		return nil, err
	}
	return s.IssueTokenPairForUser(ctx, user, deviceName)
}

func (s *Service) LoginPassword(ctx context.Context, loginOrEmail, password, deviceName string) (*versusv1.AuthTokenPair, error) {
	user, pwHash, err := s.store.GetPasswordAuthByLogin(ctx, loginOrEmail)
	if err != nil {
		return nil, err
	}
	if pwHash == "" || !verifyPasswordPBKDF2(password, pwHash) {
		return nil, store.ErrInvalidCredentials
	}
	return s.IssueTokenPairForUser(ctx, user, deviceName)
}
