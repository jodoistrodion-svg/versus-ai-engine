package server

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"sync"
	"time"

	versusv1 "github.com/versus-ai/versus/gen/go/versus/v1"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/auth"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/config"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/federation"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/search"
	"github.com/versus-ai/versus/services/cloud-gateway/internal/store"
	"google.golang.org/grpc"
	"google.golang.org/grpc/health"
	grpc_health_v1 "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/reflection"
)

// Runtime encapsulates the running Go Cloud Gateway (gRPC + HTTP/WebSocket edge + PostgreSQL auth store).
type Runtime struct {
	cfg        config.Config
	pgStore    *store.Store
	authSvc    *auth.Service
	fed        *federation.Client
	grpcServer *grpc.Server
	grpcLis    net.Listener
	httpServer *http.Server
	httpLis    net.Listener

	stopOnce sync.Once
	errCh    chan error
}

func Start(cfg config.Config) (*Runtime, error) {
	if err := cfg.Validate(); err != nil {
		return nil, fmt.Errorf("invalid gateway config: %w", err)
	}

	pgStore, err := store.Open(context.Background(), cfg.PostgresDSN)
	if err != nil {
		return nil, fmt.Errorf("open postgres store: %w", err)
	}

	jwtMgr, err := auth.NewJWTManager(cfg.JWTSecretSeedHex)
	if err != nil {
		_ = pgStore.Close()
		return nil, fmt.Errorf("init jwt manager: %w", err)
	}

	oidcVerifier := auth.NewGoogleOIDCVerifier(auth.OIDCConfig{
		ClientID:           cfg.GoogleClientID,
		ClientSecret:       cfg.GoogleClientSecret,
		AuthURL:            cfg.GoogleAuthURL,
		TokenURL:           cfg.GoogleTokenURL,
		JWKSURL:            cfg.GoogleJWKSURL,
		DefaultRedirectURI: cfg.GoogleRedirectURI,
	})
	authSvc := auth.NewService(pgStore, jwtMgr, oidcVerifier)

	fedClient := federation.NewClient(cfg.FederationURL, cfg.InternalSecret, cfg.FederationTimeout)
	searcher := search.NewSearcher(cfg.SearXNGURL)

	grpcLis, err := net.Listen("tcp", cfg.GRPCAddr)
	if err != nil {
		_ = pgStore.Close()
		return nil, fmt.Errorf("listen grpc %s: %w", cfg.GRPCAddr, err)
	}

	httpLis, err := net.Listen("tcp", cfg.HTTPAddr)
	if err != nil {
		_ = grpcLis.Close()
		_ = pgStore.Close()
		return nil, fmt.Errorf("listen http %s: %w", cfg.HTTPAddr, err)
	}

	grpcSrv := grpc.NewServer(
		grpc.UnaryInterceptor(unaryJWTInterceptor(jwtMgr)),
		grpc.StreamInterceptor(streamJWTInterceptor(jwtMgr)),
	)
	gatewaySvc := NewGatewayGRPCServer(cfg.Version, fedClient, searcher, authSvc)
	versusv1.RegisterCloudGatewayServiceServer(grpcSrv, gatewaySvc)

	healthSrv := health.NewServer()
	healthSrv.SetServingStatus("", grpc_health_v1.HealthCheckResponse_SERVING)
	healthSrv.SetServingStatus("versus.v1.CloudGatewayService", grpc_health_v1.HealthCheckResponse_SERVING)
	grpc_health_v1.RegisterHealthServer(grpcSrv, healthSrv)
	reflection.Register(grpcSrv)

	edgeSrv := NewHTTPWSServer(cfg.Version, fedClient, searcher, authSvc)
	httpSrv := &http.Server{
		Handler:           edgeSrv.Handler(),
		ReadHeaderTimeout: 10 * time.Second,
	}

	rt := &Runtime{
		cfg:        cfg,
		pgStore:    pgStore,
		authSvc:    authSvc,
		fed:        fedClient,
		grpcServer: grpcSrv,
		grpcLis:    grpcLis,
		httpServer: httpSrv,
		httpLis:    httpLis,
		errCh:      make(chan error, 2),
	}

	go func() {
		if err := grpcSrv.Serve(grpcLis); err != nil && !errors.Is(err, grpc.ErrServerStopped) {
			rt.errCh <- fmt.Errorf("gateway grpc serve: %w", err)
		}
	}()
	go func() {
		if err := httpSrv.Serve(httpLis); err != nil && !errors.Is(err, http.ErrServerClosed) {
			rt.errCh <- fmt.Errorf("gateway http serve: %w", err)
		}
	}()

	return rt, nil
}

func (r *Runtime) Store() *store.Store {
	return r.pgStore
}

func (r *Runtime) AuthService() *auth.Service {
	return r.authSvc
}

func (r *Runtime) GRPCAddr() string {
	return r.grpcLis.Addr().String()
}

func (r *Runtime) HTTPAddr() string {
	return r.httpLis.Addr().String()
}

func (r *Runtime) Errors() <-chan error {
	return r.errCh
}

func (r *Runtime) Stop(ctx context.Context) error {
	var shutdownErr error
	r.stopOnce.Do(func() {
		stopped := make(chan struct{})
		go func() {
			r.grpcServer.GracefulStop()
			close(stopped)
		}()
		select {
		case <-stopped:
		case <-ctx.Done():
			r.grpcServer.Stop()
		}
		if err := r.httpServer.Shutdown(ctx); err != nil && !errors.Is(err, http.ErrServerClosed) {
			shutdownErr = errors.Join(shutdownErr, err)
		}
		if r.pgStore != nil {
			if err := r.pgStore.Close(); err != nil {
				shutdownErr = errors.Join(shutdownErr, err)
			}
		}
	})
	return shutdownErr
}
