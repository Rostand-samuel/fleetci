package main

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"math/rand"
	"net/http"
	"os"
	"os/signal"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

var (
	appVersion = getEnv("APP_VERSION", "v1.0.0")
	faultMode  = getEnv("FAULT_MODE", "") // "", "latency", "error", "memory"
	faultRate  = getEnvFloat("FAULT_RATE", 1.0)
	faultMs    = getEnvInt("FAULT_LATENCY_MS", 450)

	requestsTotal = prometheus.NewCounterVec(
		prometheus.CounterOpts{
			Name: "edge_http_requests_total",
			Help: "Total HTTP requests processed by the Edge service.",
		},
		[]string{"version", "status"},
	)
	requestDuration = prometheus.NewHistogramVec(
		prometheus.HistogramOpts{
			Name:    "edge_http_request_duration_seconds",
			Help:    "Request latency distribution.",
			Buckets: []float64{0.002, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5},
		},
		[]string{"version"},
	)
	appInfo = prometheus.NewGaugeVec(
		prometheus.GaugeOpts{
			Name: "edge_app_info",
			Help: "Active application version and architecture.",
		},
		[]string{"version", "arch"},
	)

	memHogMu sync.Mutex
	memHog   [][]byte
	reqSeq   atomic.Uint64
)

func init() {
	prometheus.MustRegister(requestsTotal, requestDuration, appInfo)
	appInfo.WithLabelValues(appVersion, runtime.GOARCH).Set(1)
}

func loadExternalSecret(path string) string {
	if path == "" {
		return ""
	}
	b, err := os.ReadFile(path)
	if err != nil {
		log.Printf("warning: secret file unreadable (%s): %v", path, err)
		return ""
	}
	return strings.TrimSpace(string(b))
}

func nextRequestID(r *http.Request) string {
	if id := strings.TrimSpace(r.Header.Get("X-Request-ID")); id != "" {
		return id
	}
	seq := reqSeq.Add(1)
	return fmt.Sprintf("edge-%d-%d", time.Now().UnixNano(), seq)
}

func logStructuredRequest(reqID, method, path, status string, duration time.Duration) {
	entry, err := json.Marshal(map[string]any{
		"ts":         time.Now().UTC().Format(time.RFC3339Nano),
		"level":      "info",
		"request_id": reqID,
		"method":     method,
		"path":       path,
		"status":     status,
		"latency_ms": float64(duration.Microseconds()) / 1000.0,
		"version":    appVersion,
		"arch":       runtime.GOARCH,
		"fault_mode": faultMode,
	})
	if err == nil {
		log.Println(string(entry))
	}
}

func newMux(secret string) *http.ServeMux {
	mux := http.NewServeMux()

	mux.HandleFunc("/healthz", func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	})

	mux.HandleFunc("/process", func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		status := "200"
		reqID := nextRequestID(r)
		w.Header().Set("X-Request-ID", reqID)

		defer func() {
			elapsed := time.Since(start)
			requestDuration.WithLabelValues(appVersion).Observe(elapsed.Seconds())
			requestsTotal.WithLabelValues(appVersion, status).Inc()
			logStructuredRequest(reqID, r.Method, r.URL.Path, status, elapsed)
		}()

		if secret != "" && r.Header.Get("X-Edge-Token") != secret {
			status = "401"
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}

		if faultMode != "" && rand.Float64() <= faultRate {
			switch faultMode {
			case "latency":
				time.Sleep(time.Duration(faultMs) * time.Millisecond)
			case "error":
				status = "500"
				http.Error(w, "simulated edge failure", http.StatusInternalServerError)
				return
			case "memory":
				memHogMu.Lock()
				buf := make([]byte, 10*1024*1024)
				for i := 0; i < len(buf); i += 4096 {
					buf[i] = 1
				}
				memHog = append(memHog, buf)
				memHogMu.Unlock()
			}
		}

		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status":     "ok",
			"request_id": reqID,
			"version":    appVersion,
			"arch":       runtime.GOARCH,
			"ts":         time.Now().UTC().Format(time.RFC3339Nano),
		})
	})

	mux.Handle("/metrics", promhttp.Handler())
	return mux
}

func main() {
	port := getEnv("PORT", "8080")
	secret := loadExternalSecret(getEnv("API_SECRET_FILE", ""))

	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           newMux(secret),
		ReadHeaderTimeout: 5 * time.Second,
	}

	go func() {
		log.Printf("edge-app %s (%s) listening on :%s", appVersion, runtime.GOARCH, port)
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("server error: %v", err)
		}
	}()

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGINT, syscall.SIGTERM)
	<-stop

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	_ = srv.Shutdown(ctx)
}

func getEnv(k, def string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return def
}

func getEnvInt(k string, def int) int {
	if v := os.Getenv(k); v != "" {
		if n, err := strconv.Atoi(v); err == nil {
			return n
		}
	}
	return def
}

func getEnvFloat(k string, def float64) float64 {
	if v := os.Getenv(k); v != "" {
		if f, err := strconv.ParseFloat(v, 64); err == nil {
			return f
		}
	}
	return def
}
