package gateway

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const validBody = `{"model":"mock-model","messages":[{"role":"user","content":"hello"}],"stream":false}`

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func request(body string) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json")
	return r
}

func TestNewHandlerRejectsInvalidConfiguration(t *testing.T) {
	for _, target := range []string{"", "/relative", "ftp://localhost/x", "http://user:pass@localhost/x", "http://localhost:bad/x", "http://localhost/x#fragment"} {
		if _, err := NewHandler(target, &http.Client{}); err == nil {
			t.Errorf("accepted invalid target %q", target)
		}
	}
	if _, err := NewHandler("http://localhost/x", nil); err == nil {
		t.Error("accepted nil HTTP client")
	}
}

func TestRequestValidationDoesNotCallUpstream(t *testing.T) {
	var calls atomic.Int32
	client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
		calls.Add(1)
		return nil, errors.New("must not be called")
	})}
	h, err := NewHandler("http://127.0.0.1:8001/v1/chat/completions", client)
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		name, method, path, contentType, body string
		status                                int
	}{
		{"path", "POST", "/unknown", "application/json", validBody, 404},
		{"method", "GET", "/v1/chat/completions", "application/json", "", 405},
		{"media", "POST", "/v1/chat/completions", "text/plain", validBody, 415},
		{"json", "POST", "/v1/chat/completions", "application/json", "{private-input", 400},
		{"array", "POST", "/v1/chat/completions", "application/json", "[]", 400},
		{"null", "POST", "/v1/chat/completions", "application/json", "null", 400},
		{"stream-type", "POST", "/v1/chat/completions", "application/json", `{"stream":"false"}`, 400},
		{"stream-null", "POST", "/v1/chat/completions", "application/json", `{"stream":null}`, 400},
		{"stream-pending", "POST", "/v1/chat/completions", "application/json", `{"stream":true}`, 501},
		{"body-limit", "POST", "/v1/chat/completions", "application/json", strings.Repeat("x", 16*1024+1), 413},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			r := httptest.NewRequest(tc.method, tc.path, strings.NewReader(tc.body))
			r.Header.Set("Content-Type", tc.contentType)
			w := httptest.NewRecorder()
			h.ServeHTTP(w, r)
			if w.Code != tc.status {
				t.Fatalf("status=%d, want %d", w.Code, tc.status)
			}
			if strings.Contains(w.Body.String(), "private-input") {
				t.Error("request contents were reflected in error")
			}
			if tc.status == 405 && w.Header().Get("Allow") != "POST" {
				t.Error("405 must advertise Allow: POST")
			}
		})
	}
	if calls.Load() != 0 {
		t.Fatalf("invalid requests reached upstream %d times", calls.Load())
	}
}

func TestForwardPreservesBodyAndUsesConfiguredEndpoint(t *testing.T) {
	type observed struct{ body, path, query, authorization, host string }
	received := make(chan observed, 1)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		received <- observed{string(body), r.URL.Path, r.URL.RawQuery, r.Header.Get("Authorization"), r.Host}
		w.Header().Set("Content-Type", "application/json; charset=utf-8")
		_, _ = io.WriteString(w, `{"unchanged":true}`)
	}))
	defer upstream.Close()
	h, err := NewHandler(upstream.URL+"/configured/backend?fixed=yes", upstream.Client())
	if err != nil {
		t.Fatal(err)
	}
	body := ` {"model":"mock-model","stream":false,"temperature":0.7,"messages":[]} `
	r := httptest.NewRequest("POST", "/v1/chat/completions?target=http://untrusted.invalid", strings.NewReader(body))
	r.Header.Set("Content-Type", "application/json; charset=utf-8")
	r.Header.Set("Authorization", "Bearer downstream-only")
	r.Host = "downstream.example"
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != 200 || w.Body.String() != `{"unchanged":true}` {
		t.Fatalf("unexpected response: %d %q", w.Code, w.Body.String())
	}
	select {
	case got := <-received:
		if got.body != body || got.path != "/configured/backend" || got.query != "fixed=yes" {
			t.Fatalf("request changed or routed from downstream URL: %+v", got)
		}
		if got.authorization != "" || got.host == "downstream.example" {
			t.Error("downstream credentials/Host copied to upstream")
		}
	default:
		t.Fatal("upstream did not receive request")
	}
}

func TestUpstreamErrorStatusBodyAndAllowedHeadersArePreserved(t *testing.T) {
	for _, status := range []int{429, 503} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				w.Header().Set("Retry-After", "3")
				w.Header().Set("Connection", "X-Hop")
				w.Header().Set("X-Hop", "do-not-forward")
				w.WriteHeader(status)
				_, _ = io.WriteString(w, `{"error":{"code":"worker_overloaded"}}`)
			}))
			defer upstream.Close()
			h, err := NewHandler(upstream.URL, upstream.Client())
			if err != nil {
				t.Fatal(err)
			}
			w := httptest.NewRecorder()
			h.ServeHTTP(w, request(validBody))
			if w.Code != status || w.Body.String() != `{"error":{"code":"worker_overloaded"}}` {
				t.Fatalf("upstream error changed: %d %q", w.Code, w.Body.String())
			}
			if w.Header().Get("Retry-After") != "3" || w.Header().Get("X-Hop") != "" || w.Header().Get("Connection") != "" {
				t.Error("allowed headers missing or hop headers forwarded")
			}
		})
	}
}

type observedBody struct {
	reader io.Reader
	closed bool
}

func (b *observedBody) Read(p []byte) (int, error) { return b.reader.Read(p) }
func (b *observedBody) Close() error               { b.closed = true; return nil }

type failedReader struct{ err error }

func (r failedReader) Read([]byte) (int, error) { return 0, r.err }

func TestFailureMappingAndResponseBodyClosure(t *testing.T) {
	cases := []struct {
		name      string
		sendError error
		reader    io.Reader
		status    int
	}{
		{"transport", errors.New("backend dial failed"), nil, 502},
		{"deadline", context.DeadlineExceeded, nil, 504},
		{"read-error", nil, failedReader{io.ErrUnexpectedEOF}, 502},
		{"read-deadline", nil, failedReader{context.DeadlineExceeded}, 504},
		{"oversized", nil, strings.NewReader(strings.Repeat("x", 1024*1024+1)), 502},
		{"success-close", nil, strings.NewReader(`{"ok":true}`), 200},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			body := &observedBody{reader: tc.reader}
			client := &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
				if tc.sendError != nil {
					return nil, tc.sendError
				}
				return &http.Response{StatusCode: 200, Header: http.Header{"Content-Type": {"application/json"}}, Body: body}, nil
			})}
			h, err := NewHandler("http://configured.invalid/completion", client)
			if err != nil {
				t.Fatal(err)
			}
			w := httptest.NewRecorder()
			h.ServeHTTP(w, request(validBody))
			if w.Code != tc.status {
				t.Errorf("status=%d, want %d", w.Code, tc.status)
			}
			if tc.sendError == nil && !body.closed {
				t.Error("upstream response body was not closed")
			}
		})
	}
}

func TestRedirectIsReturnedWithoutFollowingAnotherTarget(t *testing.T) {
	var followed atomic.Int32
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		followed.Add(1)
		_, _ = io.WriteString(w, "unexpected follow")
	}))
	defer target.Close()
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Location", target.URL)
		w.WriteHeader(http.StatusTemporaryRedirect)
		_, _ = io.WriteString(w, "redirect response")
	}))
	defer upstream.Close()
	h, err := NewHandler(upstream.URL, upstream.Client())
	if err != nil {
		t.Fatal(err)
	}
	w := httptest.NewRecorder()
	h.ServeHTTP(w, request(validBody))
	if w.Code != 307 || followed.Load() != 0 {
		t.Fatalf("status=%d, followed=%d", w.Code, followed.Load())
	}
	if w.Header().Get("Location") != target.URL {
		t.Error("redirect response lost its Location header")
	}
}

func TestDownstreamCancellationReachesUpstream(t *testing.T) {
	entered := make(chan struct{})
	cancelled := make(chan struct{})
	stop := make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		close(entered)
		select {
		case <-r.Context().Done():
			close(cancelled)
		case <-stop:
		}
	}))
	h, err := NewHandler(upstream.URL, upstream.Client())
	if err != nil {
		upstream.Close()
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	t.Cleanup(func() {
		cancel()
		close(stop)
		select {
		case <-done:
		case <-time.After(time.Second):
			t.Error("gateway handler did not exit")
		}
		upstream.Close()
	})
	go func() {
		h.ServeHTTP(httptest.NewRecorder(), request(validBody).WithContext(ctx))
		close(done)
	}()
	select {
	case <-entered:
	case <-done:
		t.Fatal("handler returned before calling upstream")
	case <-time.After(time.Second):
		t.Fatal("upstream was not called")
	}
	cancel()
	select {
	case <-cancelled:
	case <-time.After(time.Second):
		t.Error("upstream did not observe cancellation")
	}
}
