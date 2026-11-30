package server

import (
	"context"
	"errors"
	"strings"
	"time"
	"unicode/utf8"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/federation"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/search"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/store"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
)

const streamChunkRuneSize = 256

type GatewayGRPCServer struct {
	versusv1.UnimplementedCloudGatewayServiceServer

	version   string
	startedAt time.Time
	fed       *federation.Client
	searcher  *search.Searcher
	authSvc   *auth.Service
}

func NewGatewayGRPCServer(version string, fed *federation.Client, searcher *search.Searcher, authSvc *auth.Service) *GatewayGRPCServer {
	return &GatewayGRPCServer{
		version:   version,
		startedAt: time.Now(),
		fed:       fed,
		searcher:  searcher,
		authSvc:   authSvc,
	}
}

func (s *GatewayGRPCServer) Health(ctx context.Context, _ *versusv1.HealthRequest) (*versusv1.GatewayHealthResponse, error) {
	resp := &versusv1.GatewayHealthResponse{
		Service:       "versus-cloud-gateway",
		Version:       s.version,
		Status:        "healthy",
		UptimeSeconds: int64(time.Since(s.startedAt).Seconds()),
	}

	fedHealth, err := s.fed.Health(ctx)
	if err != nil {
		resp.Status = "degraded"
		resp.FederationHealthy = false
		resp.FederationStatus = err.Error()
		return resp, nil
	}

	resp.FederationHealthy = fedHealth.Status == "healthy"
	resp.FederationTotalProviders = int32(fedHealth.TotalProviders)
	resp.FederationStatus = fedHealth.Status
	if !resp.FederationHealthy {
		resp.Status = "degraded"
	}
	return resp, nil
}

func (s *GatewayGRPCServer) ExchangeOAuthCode(ctx context.Context, req *versusv1.ExchangeOAuthCodeRequest) (*versusv1.AuthTokenPair, error) {
	if s.authSvc == nil {
		return nil, status.Error(codes.Unavailable, "auth service unavailable")
	}
	pair, err := s.authSvc.ExchangeOAuthCode(ctx, req)
	if err != nil {
		return nil, status.Errorf(codes.Unauthenticated, "oauth exchange failed: %v", err)
	}
	return pair, nil
}

func (s *GatewayGRPCServer) RefreshSession(ctx context.Context, req *versusv1.RefreshSessionRequest) (*versusv1.AuthTokenPair, error) {
	if s.authSvc == nil {
		return nil, status.Error(codes.Unavailable, "auth service unavailable")
	}
	pair, err := s.authSvc.RefreshSession(ctx, req.GetRefreshToken())
	if err != nil {
		if errors.Is(err, store.ErrRefreshTokenReplay) || errors.Is(err, store.ErrRefreshTokenExpired) || errors.Is(err, store.ErrRefreshTokenInvalid) {
			return nil, status.Errorf(codes.Unauthenticated, "%v", err)
		}
		return nil, status.Errorf(codes.Internal, "refresh session: %v", err)
	}
	return pair, nil
}

func (s *GatewayGRPCServer) RevokeSession(ctx context.Context, req *versusv1.RevokeSessionRequest) (*versusv1.RevokeSessionResponse, error) {
	claims, ok := ClaimsFromContext(ctx)
	if !ok {
		return nil, status.Error(codes.Unauthenticated, "authentication required")
	}
	revoked, err := s.authSvc.RevokeSession(ctx, claims.Sub, req.GetRefreshToken(), req.GetRevokeAll())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "revoke session: %v", err)
	}
	return &versusv1.RevokeSessionResponse{Revoked: revoked}, nil
}

func (s *GatewayGRPCServer) GetCurrentUser(ctx context.Context, _ *versusv1.GetCurrentUserRequest) (*versusv1.UserProfile, error) {
	claims, ok := ClaimsFromContext(ctx)
	if !ok {
		return nil, status.Error(codes.Unauthenticated, "authentication required")
	}
	u, err := s.authSvc.Store().GetUserByID(ctx, claims.Sub)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return nil, status.Error(codes.NotFound, "user not found")
		}
		return nil, status.Errorf(codes.Internal, "get user: %v", err)
	}
	return u, nil
}

func (s *GatewayGRPCServer) SyncMessages(ctx context.Context, req *versusv1.SyncMessagesRequest) (*versusv1.SyncMessagesResponse, error) {
	claims, ok := ClaimsFromContext(ctx)
	if !ok {
		return nil, status.Error(codes.Unauthenticated, "authentication required")
	}
	msgs, err := s.authSvc.Store().SyncMessages(ctx, claims.Sub, req.GetSessionId(), req.GetSinceUnix(), req.GetPushMessages())
	if err != nil {
		return nil, status.Errorf(codes.Internal, "sync messages: %v", err)
	}
	return &versusv1.SyncMessagesResponse{
		Messages:       msgs,
		ServerTimeUnix: time.Now().Unix(),
	}, nil
}

func (s *GatewayGRPCServer) ListProviders(ctx context.Context, _ *versusv1.ListProvidersRequest) (*versusv1.ListProvidersResponse, error) {
	providers, err := s.fed.ListProviders(ctx)
	if err != nil {
		return nil, status.Errorf(codes.Unavailable, "federation list providers failed: %v", err)
	}
	return &versusv1.ListProvidersResponse{
		Total:     int32(len(providers)),
		Providers: providers,
	}, nil
}

func (s *GatewayGRPCServer) ListModels(ctx context.Context, _ *versusv1.ListModelsRequest) (*versusv1.ListModelsResponse, error) {
	models, err := s.fed.ListModels(ctx)
	if err != nil {
		return nil, status.Errorf(codes.Unavailable, "federation list models failed: %v", err)
	}
	return &versusv1.ListModelsResponse{
		Models: models,
	}, nil
}

func (s *GatewayGRPCServer) StreamChatCompletion(req *versusv1.ChatCompletionRequest, stream versusv1.CloudGatewayService_StreamChatCompletionServer) error {
	claims, ok := ClaimsFromContext(stream.Context())
	if !ok {
		return status.Error(codes.Unauthenticated, "authentication required")
	}
	if len(req.GetMessages()) == 0 {
		return status.Error(codes.InvalidArgument, "messages must not be empty")
	}
	if err := s.authSvc.Store().ConsumeTokenQuota(stream.Context(), claims.Sub, 1); err != nil {
		if errors.Is(err, store.ErrQuotaExceeded) {
			return status.Error(codes.ResourceExhausted, err.Error())
		}
		return status.Errorf(codes.Internal, "quota check: %v", err)
	}

	result, err := s.fed.ChatCompletion(stream.Context(), req)
	if err != nil {
		return status.Errorf(codes.Unavailable, "federation chat completion failed: %v", err)
	}
	if extraTokens := int64(result.PromptTokens + result.CompletionTokens - 1); extraTokens > 0 {
		_ = s.authSvc.Store().ConsumeTokenQuota(context.Background(), claims.Sub, extraTokens)
	}

	chunks := splitUTF8Chunks(result.Content, streamChunkRuneSize)
	if len(chunks) == 0 {
		return stream.Send(&versusv1.ChatCompletionChunk{
			RequestId:        result.ID,
			Model:            result.Model,
			ProviderSlug:     result.ProviderSlug,
			DeltaContent:     "",
			FinishReason:     result.FinishReason,
			Done:             true,
			PromptTokens:     result.PromptTokens,
			CompletionTokens: result.CompletionTokens,
		})
	}

	for i, delta := range chunks {
		isLast := i == len(chunks)-1
		chunk := &versusv1.ChatCompletionChunk{
			RequestId:    result.ID,
			Model:        result.Model,
			ProviderSlug: result.ProviderSlug,
			DeltaContent: delta,
			Done:         isLast,
		}
		if isLast {
			chunk.FinishReason = result.FinishReason
			chunk.PromptTokens = result.PromptTokens
			chunk.CompletionTokens = result.CompletionTokens
		}
		if err := stream.Send(chunk); err != nil {
			return err
		}
	}
	return nil
}

func (s *GatewayGRPCServer) WebSearch(ctx context.Context, req *versusv1.WebSearchRequest) (*versusv1.WebSearchResponse, error) {
	if s.searcher == nil {
		return nil, status.Error(codes.Unavailable, "web search service not initialized")
	}
	if strings.TrimSpace(req.GetQuery()) == "" {
		return nil, status.Error(codes.InvalidArgument, "query is required")
	}
	resp, err := s.searcher.Search(ctx, req)
	if err != nil {
		return nil, status.Errorf(codes.Unavailable, "web search failed: %v", err)
	}
	return resp, nil
}

func splitUTF8Chunks(s string, maxRunes int) []string {
	if s == "" {
		return nil
	}
	if maxRunes <= 0 {
		return []string{s}
	}
	var out []string
	start := 0
	count := 0
	for idx := range s {
		if count == maxRunes {
			out = append(out, s[start:idx])
			start = idx
			count = 0
		}
		count++
	}
	if start < len(s) && utf8.ValidString(s[start:]) {
		out = append(out, s[start:])
	}
	return out
}
