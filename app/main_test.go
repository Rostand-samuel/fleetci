package main

import (
	"net/http"
	"net/http/httptest"
	"sort"
	"testing"
	"time"
)

func TestHealthz(t *testing.T) {
	mux := newMux("")
	req := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200, got %d", rec.Code)
	}
}

func TestSecretEnforcement(t *testing.T) {
	mux := newMux("top-secret-runtime-token")

	req := httptest.NewRequest(http.MethodGet, "/process", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 without token, got %d", rec.Code)
	}

	req2 := httptest.NewRequest(http.MethodGet, "/process", nil)
	req2.Header.Set("X-Edge-Token", "top-secret-runtime-token")
	rec2 := httptest.NewRecorder()
	mux.ServeHTTP(rec2, req2)
	if rec2.Code != http.StatusOK {
		t.Fatalf("expected 200 with valid token, got %d", rec2.Code)
	}
}

func TestLatencyBudgetP99(t *testing.T) {
	mux := newMux("")
	const n = 200
	durations := make([]time.Duration, 0, n)

	for i := 0; i < n; i++ {
		req := httptest.NewRequest(http.MethodGet, "/process", nil)
		rec := httptest.NewRecorder()
		start := time.Now()
		mux.ServeHTTP(rec, req)
		durations = append(durations, time.Since(start))
		if rec.Code != http.StatusOK {
			t.Fatalf("unexpected status %d", rec.Code)
		}
	}

	sort.Slice(durations, func(i, j int) bool { return durations[i] < durations[j] })
	p99 := durations[int(float64(n)*0.99)-1]
	const budget = 10 * time.Millisecond
	if p99 > budget {
		t.Fatalf("p99 latency budget exceeded: got %v > %v", p99, budget)
	}
}

func TestRequestIDPropagation(t *testing.T) {
	mux := newMux("")

	req1 := httptest.NewRequest(http.MethodGet, "/process", nil)
	rec1 := httptest.NewRecorder()
	mux.ServeHTTP(rec1, req1)
	if rec1.Header().Get("X-Request-ID") == "" {
		t.Fatalf("expected generated X-Request-ID header")
	}

	req2 := httptest.NewRequest(http.MethodGet, "/process", nil)
	req2.Header.Set("X-Request-ID", "trace-demo-123")
	rec2 := httptest.NewRecorder()
	mux.ServeHTTP(rec2, req2)
	if got := rec2.Header().Get("X-Request-ID"); got != "trace-demo-123" {
		t.Fatalf("expected echoed X-Request-ID trace-demo-123, got %q", got)
	}
}
