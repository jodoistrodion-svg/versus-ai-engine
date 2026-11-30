package server

import (
	"context"
	"crypto/subtle"
	"net/http"
	"net/url"
	"strings"

	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/metadata"
	"google.golang.org/grpc/status"
)

func tokenMatches(expected, provided string) bool {
	if expected == "" || provided == "" {
		return false
	}
	if len(expected) != len(provided) {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(expected), []byte(provided)) == 1
}

func extractGRPCToken(ctx context.Context) string {
	md, ok := metadata.FromIncomingContext(ctx)
	if !ok {
		return ""
	}
	if vals := md.Get("authorization"); len(vals) > 0 {
		raw := strings.TrimSpace(vals[0])
		if len(raw) > 7 && strings.EqualFold(raw[:7], "bearer ") {
			return strings.TrimSpace(raw[7:])
		}
	}
	if vals := md.Get("x-agent-token"); len(vals) > 0 {
		return strings.TrimSpace(vals[0])
	}
	return ""
}

func isPublicGRPCMethod(fullMethod string) bool {
	switch fullMethod {
	case "/grpc.health.v1.Health/Check",
		"/grpc.health.v1.Health/Watch",
		"/versus.v1.LocalAgentService/Health":
		return true
	default:
		return false
	}
}

func unaryTokenInterceptor(expectedToken string) grpc.UnaryServerInterceptor {
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, handler grpc.UnaryHandler) (any, error) {
		if isPublicGRPCMethod(info.FullMethod) {
			return handler(ctx, req)
		}
		if !tokenMatches(expectedToken, extractGRPCToken(ctx)) {
			return nil, status.Error(codes.Unauthenticated, "missing or invalid local agent session token")
		}
		return handler(ctx, req)
	}
}

func streamTokenInterceptor(expectedToken string) grpc.StreamServerInterceptor {
	return func(srv any, ss grpc.ServerStream, info *grpc.StreamServerInfo, handler grpc.StreamHandler) error {
		if isPublicGRPCMethod(info.FullMethod) {
			return handler(srv, ss)
		}
		if !tokenMatches(expectedToken, extractGRPCToken(ss.Context())) {
			return status.Error(codes.Unauthenticated, "missing or invalid local agent session token")
		}
		return handler(srv, ss)
	}
}

func extractHTTPToken(r *http.Request) string {
	auth := strings.TrimSpace(r.Header.Get("Authorization"))
	if len(auth) > 7 && strings.EqualFold(auth[:7], "bearer ") {
		return strings.TrimSpace(auth[7:])
	}
	if tok := strings.TrimSpace(r.Header.Get("X-Agent-Token")); tok != "" {
		return tok
	}
	return strings.TrimSpace(r.URL.Query().Get("token"))
}

func isAllowedLoopbackOrigin(r *http.Request) bool {
	origin := strings.TrimSpace(r.Header.Get("Origin"))
	if origin == "" {
		return true
	}
	parsed, err := url.Parse(origin)
	if err != nil {
		return false
	}
	if parsed.Scheme == "app" || parsed.Scheme == "file" {
		return true
	}
	host := strings.ToLower(parsed.Hostname())
	return host == "127.0.0.1" || host == "localhost" || host == "::1"
}
