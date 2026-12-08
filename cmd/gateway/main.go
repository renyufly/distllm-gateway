package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"distllm-gateway/internal/gateway"
)

func run() error {
	listen := flag.String("listen", "127.0.0.1:8080", "gateway listen address")
	upstream := flag.String("upstream", "http://127.0.0.1:8001/v1/chat/completions", "full configured completion endpoint")
	timeout := flag.Duration("upstream-timeout", 35*time.Second, "total upstream request timeout for non-stream phase")
	flag.Parse()
	if *timeout <= 0 {
		return errors.New("upstream-timeout must be positive")
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.MaxIdleConns = 64
	transport.MaxIdleConnsPerHost = 16
	transport.IdleConnTimeout = 90 * time.Second
	transport.DisableCompression = true
	defer transport.CloseIdleConnections()
	handler, err := gateway.NewHandler(*upstream, &http.Client{Transport: transport, Timeout: *timeout})
	if err != nil {
		return err
	}
	server := &http.Server{
		Addr: *listen, Handler: handler, ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout: 10 * time.Second, IdleTimeout: 60 * time.Second,
		// Non-stream phase only. Revisit total write limits before adding SSE.
		WriteTimeout: *timeout + 5*time.Second, MaxHeaderBytes: 16 * 1024,
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	serveError := make(chan error, 1)
	go func() { serveError <- server.ListenAndServe() }()
	slog.Info("gateway starting", "listen", *listen, "mode", "single_backend_nonstream")
	select {
	case err := <-serveError:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case <-ctx.Done():
		shutdown, stop := context.WithTimeout(context.Background(), 5*time.Second)
		defer stop()
		if err := server.Shutdown(shutdown); err != nil {
			_ = server.Close()
			return err
		}
	}
	return nil
}

func main() {
	if err := run(); err != nil {
		_, _ = fmt.Fprintln(os.Stderr, "gateway stopped:", err)
		os.Exit(1)
	}
}
