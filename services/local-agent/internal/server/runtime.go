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
	"github.com/versus-ai/versus/services/local-agent/internal/config"
	"github.com/versus-ai/versus/services/local-agent/internal/events"
	"github.com/versus-ai/versus/services/local-agent/internal/secrets"
	"github.com/versus-ai/versus/services/local-agent/internal/storage"
	"google.golang.org/grpc"
	"google.golang.org/grpc/health"
	grpc_health_v1 "google.golang.org/grpc/health/grpc_health_v1"
	"google.golang.org/grpc/reflection"
)

// Runtime encapsulates the running gRPC server, WebSocket/HTTP server, SQLite WAL store, and secret vault.
type Runtime struct {
	cfg        config.Config
	store      *storage.Store
	vault      *secrets.Vault
	hub        *events.Hub
	agentSvc   *AgentGRPCServer
	grpcServer *grpc.Server
	grpcLis    net.Listener
	httpServer *http.Server
	wsLis      net.Listener

	stopOnce sync.Once
	errCh    chan error
}

// Start boots all subsystems and binds loopback TCP listeners for both gRPC and WebSocket.
func Start(cfg config.Config) (*Runtime, error) {
	if err := cfg.Validate(); err != nil {
		return nil, fmt.Errorf("invalid config: %w", err)
	}

	store, err := storage.Open(cfg.DataDir)
	if err != nil {
		return nil, fmt.Errorf("open storage: %w", err)
	}

	vault, err := secrets.NewVault(store, cfg.DataDir)
	if err != nil {
		_ = store.Close()
		return nil, fmt.Errorf("init secret vault: %w", err)
	}

	hub := events.NewHub()

	grpcLis, err := net.Listen("tcp", cfg.GRPCAddr)
	if err != nil {
		_ = store.Close()
		return nil, fmt.Errorf("listen grpc %s: %w", cfg.GRPCAddr, err)
	}

	wsLis, err := net.Listen("tcp", cfg.WSAddr)
	if err != nil {
		_ = grpcLis.Close()
		_ = store.Close()
		return nil, fmt.Errorf("listen ws %s: %w", cfg.WSAddr, err)
	}

	var blockedPorts []int
	if tcpAddr, ok := grpcLis.Addr().(*net.TCPAddr); ok && tcpAddr.Port > 0 {
		blockedPorts = append(blockedPorts, tcpAddr.Port)
	}
	if tcpAddr, ok := wsLis.Addr().(*net.TCPAddr); ok && tcpAddr.Port > 0 {
		blockedPorts = append(blockedPorts, tcpAddr.Port)
	}

	grpcSrv := grpc.NewServer(
		grpc.UnaryInterceptor(unaryTokenInterceptor(cfg.Token)),
		grpc.StreamInterceptor(streamTokenInterceptor(cfg.Token)),
	)
	agentSvc := NewAgentGRPCServer(cfg.Version, store, vault, hub, blockedPorts...)
	versusv1.RegisterLocalAgentServiceServer(grpcSrv, agentSvc)

	healthSrv := health.NewServer()
	healthSrv.SetServingStatus("", grpc_health_v1.HealthCheckResponse_SERVING)
	healthSrv.SetServingStatus("versus.v1.LocalAgentService", grpc_health_v1.HealthCheckResponse_SERVING)
	grpc_health_v1.RegisterHealthServer(grpcSrv, healthSrv)
	reflection.Register(grpcSrv)

	wsSrv := NewWSServer(cfg.Version, cfg.Token, store, vault, hub)
	httpSrv := &http.Server{
		Handler:           wsSrv.Handler(),
		ReadHeaderTimeout: 10 * time.Second,
	}

	rt := &Runtime{
		cfg:        cfg,
		store:      store,
		vault:      vault,
		hub:        hub,
		agentSvc:   agentSvc,
		grpcServer: grpcSrv,
		grpcLis:    grpcLis,
		httpServer: httpSrv,
		wsLis:      wsLis,
		errCh:      make(chan error, 2),
	}
	agentSvc.StartWatchers(context.Background())

	go func() {
		if err := grpcSrv.Serve(grpcLis); err != nil && !errors.Is(err, grpc.ErrServerStopped) {
			rt.errCh <- fmt.Errorf("grpc serve: %w", err)
		}
	}()
	go func() {
		if err := httpSrv.Serve(wsLis); err != nil && !errors.Is(err, http.ErrServerClosed) {
			rt.errCh <- fmt.Errorf("ws http serve: %w", err)
		}
	}()

	return rt, nil
}

func (r *Runtime) GRPCAddr() string {
	return r.grpcLis.Addr().String()
}

func (r *Runtime) WSAddr() string {
	return r.wsLis.Addr().String()
}

func (r *Runtime) Token() string {
	return r.cfg.Token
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
		if r.agentSvc != nil {
			r.agentSvc.Close()
		}
		if err := r.store.Close(); err != nil {
			shutdownErr = errors.Join(shutdownErr, err)
		}
	})
	return shutdownErr
}
