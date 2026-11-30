package server

import (
	"context"
	"net/http"
	"strings"

	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

type claimsCtxKey struct{}

var publicGRPCMethods = map[string]bool{
	"/versus.v1.CloudGatewayService/Health":            true,
	"/grpc.health.v1.Health/Check":                     true,
	"/grpc.health.v1.Health/Watch":                     true,
	"/versus.v1.CloudGatewayService/ExchangeOAuthCode": true,
	"/versus.v1.CloudGatewayService/RefreshSession":    true,
}

func ContextWithClaims(ctx context.Context, claims *auth.AccessClaims) context.Context {
	return context.WithValue(ctx, claimsCtxKey{}, claims)
}

func ClaimsFromContext(ctx context.Context) (*auth.AccessClaims, bool) {
	c, ok := ctx.Value(claimsCtxKey{}).(*auth.AccessClaims)
	return c, ok && c != nil
}

func extractBearerFromMD(ctx context.Context) (string, bool) {
	md, ok := metadata.FromIncomingContext(ctx)
	if !ok {
		return "", false
	}
	vals := md.Get("authorization")
	if len(vals) == 0 {
		return "", false
	}
	raw := strings.TrimSpace(vals[0])
	if len(raw) < 7 || !strings.EqualFold(raw[:7], "Bearer ") {
		return "", false
	}
	tok := strings.TrimSpace(raw[7:])
	return tok, tok != ""
}

func unaryJWTInterceptor(jwtMgr *auth.JWTManager) grpc.UnaryServerInterceptor {
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		if publicGRPCMethods[info.FullMethod] {
			return handler(ctx, req)
		}
		tok, ok := extractBearerFromMD(ctx)
		if !ok {
			return nil, status.Error(codes.Unauthenticated, "missing or invalid Authorization Bearer JWT")
		}
		claims, err := jwtMgr.VerifyAccessToken(tok)
		if err != nil {
			return nil, status.Errorf(codes.Unauthenticated, "jwt verification failed: %v", err)
		}
		return handler(ContextWithClaims(ctx, claims), req)
	}
}

type authedServerStream struct {
	grpc.ServerStream
	ctx context.Context
}

func (s *authedServerStream) Context() context.Context {
	return s.ctx
}

func streamJWTInterceptor(jwtMgr *auth.JWTManager) grpc.StreamServerInterceptor {
	return func(srv any, ss grpc.ServerStream, info *grpc.StreamServerInfo, handler grpc.StreamHandler) error {
		if publicGRPCMethods[info.FullMethod] {
			return handler(srv, ss)
		}
		tok, ok := extractBearerFromMD(ss.Context())
		if !ok {
			return status.Error(codes.Unauthenticated, "missing or invalid Authorization Bearer JWT")
		}
		claims, err := jwtMgr.VerifyAccessToken(tok)
		if err != nil {
			return status.Errorf(codes.Unauthenticated, "jwt verification failed: %v", err)
		}
		return handler(srv, &authedServerStream{
			ServerStream: ss,
			ctx:          ContextWithClaims(ss.Context(), claims),
		})
	}
}

func extractHTTPBearerOrQuery(r *http.Request) (string, bool) {
	raw := strings.TrimSpace(r.Header.Get("Authorization"))
	if len(raw) >= 7 && strings.EqualFold(raw[:7], "Bearer ") {
		tok := strings.TrimSpace(raw[7:])
		if tok != "" {
			return tok, true
		}
	}
	if qTok := strings.TrimSpace(r.URL.Query().Get("access_token")); qTok != "" {
		return qTok, true
	}
	return "", false
}
