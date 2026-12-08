package gateway

import (
	"bufio"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

const streamBody = `{"model":"mock-model","messages":[],"stream":true}`

func TestSSEFirstBytesBeforeCompletion(t *testing.T) {
	release := make(chan struct{})
	var releaseOnce sync.Once
	unblock := func() { releaseOnce.Do(func() { close(release) }) }
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
		_, _ = io.WriteString(w, "data: first\n\n")
		_ = http.NewResponseController(w).Flush()
		select {
		case <-release:
			_, _ = io.WriteString(w, "data: [DONE]\n\n")
		case <-r.Context().Done():
		}
	}))
	defer upstream.Close()
	h, err := NewHandler(upstream.URL, upstream.Client())
	if err != nil {
		t.Fatal(err)
	}
	gateway := httptest.NewServer(h)
	defer gateway.Close()
	defer unblock() // Unblock upstream before server cleanup, including failed assertions.
	client := &http.Client{Timeout: 3 * time.Second}
	resp, err := client.Post(gateway.URL+completionPath, "application/json", strings.NewReader(streamBody))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	reader := bufio.NewReader(resp.Body)
	first, err := reader.ReadString('\n')
	if err != nil || first != "data: first\n" {
		t.Fatalf("first=%q, err=%v", first, err)
	}
	// Upstream is still blocked: observing this line proves it wasn't buffered to EOF.
	if resp.StatusCode != 200 || resp.Header.Get("Content-Type") != "text/event-stream" {
		t.Fatalf("unexpected response: %d %v", resp.StatusCode, resp.Header)
	}
	unblock()
	rest, err := io.ReadAll(reader)
	if err != nil || string(rest) != "\ndata: [DONE]\n\n" {
		t.Fatalf("rest=%q err=%v", rest, err)
	}
}

type dataThenError struct {
	data string
	err  error
}

func (r *dataThenError) Read(p []byte) (int, error) {
	if r.data == "" {
		return 0, r.err
	}
	n := copy(p, r.data)
	r.data = r.data[n:]
	if r.data == "" {
		return n, r.err
	}
	return n, nil
}

func sseHandler(t *testing.T, status int, mediaType string, body io.ReadCloser) *Handler {
	t.Helper()
	h, err := NewHandler("http://configured.invalid/completion", &http.Client{
		Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
			return &http.Response{StatusCode: status, Body: body, Header: http.Header{
				"Content-Type": {mediaType}, "Retry-After": {"3"},
			}}, nil
		}),
	})
	if err != nil {
		t.Fatal(err)
	}
	return h
}

func TestSSEBytesPreservedIncludingDataWithEOF(t *testing.T) {
	// Larger than the transfer buffer; splitting may happen inside an event.
	want := "data: " + strings.Repeat("x", 70000) + "\n\ndata: [DONE]\n\n"
	body := &observedBody{reader: &dataThenError{want, io.EOF}}
	h := sseHandler(t, 200, "text/event-stream", body)
	w := httptest.NewRecorder()
	h.ServeHTTP(w, request(streamBody))
	if w.Body.String() != want || !w.Flushed || !body.closed {
		t.Fatalf("bytes=%d want=%d flushed=%v closed=%v", w.Body.Len(), len(want), w.Flushed, body.closed)
	}
}

func TestSSEErrorsBeforeCommit(t *testing.T) {
	for _, tc := range []struct {
		name   string
		status int
		media  string
		reader io.Reader
		want   int
	}{
		{"503", 503, "application/json", strings.NewReader(`{"error":"busy"}`), 503},
		{"wrong-media", 200, "application/json", strings.NewReader(`{}`), 502},
		{"oversized-error", 503, "application/json", strings.NewReader(strings.Repeat("x", int(MaxResponseBytes)+1)), 502},
		{"broken-error-body", 503, "application/json", failedReader{io.ErrUnexpectedEOF}, 502},
	} {
		t.Run(tc.name, func(t *testing.T) {
			body := &observedBody{reader: tc.reader}
			w := httptest.NewRecorder()
			sseHandler(t, tc.status, tc.media, body).ServeHTTP(w, request(streamBody))
			if w.Code != tc.want || !body.closed {
				t.Fatalf("status=%d closed=%v", w.Code, body.closed)
			}
			if tc.name == "503" && (w.Body.String() != `{"error":"busy"}` || w.Header().Get("Retry-After") != "3") {
				t.Fatal("upstream error body/Retry-After changed")
			}
		})
	}
}

func TestSSEReadErrorAbortsWithoutAppendingJSON(t *testing.T) {
	want := "data: partial\n\n"
	body := &observedBody{reader: &dataThenError{want, io.ErrUnexpectedEOF}}
	w := httptest.NewRecorder()
	defer func() {
		if got := recover(); got != http.ErrAbortHandler {
			t.Errorf("panic=%v", got)
		}
		if w.Code != 200 || w.Body.String() != want || !body.closed {
			t.Errorf("response=%d %q closed=%v", w.Code, w.Body.String(), body.closed)
		}
	}()
	sseHandler(t, 200, "text/event-stream", body).ServeHTTP(w, request(streamBody))
}

type failingSSEWriter struct {
	*httptest.ResponseRecorder
	mode string
}

func (w failingSSEWriter) Write(p []byte) (int, error) {
	if w.mode == "write" {
		return 0, errors.New("client disconnected")
	}
	if w.mode == "short" {
		return len(p) - 1, nil
	}
	return w.ResponseRecorder.Write(p)
}
func (w failingSSEWriter) FlushError() error { return errors.New("flush failed") }

func TestSSEWriteFailuresCloseUpstream(t *testing.T) {
	for _, mode := range []string{"write", "short", "flush"} {
		t.Run(mode, func(t *testing.T) {
			body := &observedBody{reader: strings.NewReader("data: first\n\n")}
			defer func() {
				if got := recover(); got != http.ErrAbortHandler {
					t.Errorf("panic=%v", got)
				}
				if !body.closed {
					t.Error("response Body not closed")
				}
			}()
			sseHandler(t, 200, "text/event-stream", body).ServeHTTP(
				failingSSEWriter{httptest.NewRecorder(), mode}, request(streamBody))
		})
	}
}

func TestSSEClientDisconnectCancelsUpstream(t *testing.T) {
	cancelled := make(chan struct{})
	stop := make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = io.WriteString(w, "data: first\n\n")
		_ = http.NewResponseController(w).Flush()
		select {
		case <-r.Context().Done():
			close(cancelled)
		case <-stop:
		}
	}))
	defer upstream.Close()
	defer close(stop)
	h, err := NewHandler(upstream.URL, upstream.Client())
	if err != nil {
		t.Fatal(err)
	}
	gateway := httptest.NewServer(h)
	defer gateway.Close()
	client := &http.Client{Timeout: 3 * time.Second}
	resp, err := client.Post(gateway.URL+completionPath, "application/json", strings.NewReader(streamBody))
	if err != nil {
		t.Fatal(err)
	}
	_, err = bufio.NewReader(resp.Body).ReadString('\n')
	_ = resp.Body.Close()
	if err != nil {
		t.Fatal(err)
	}
	select {
	case <-cancelled:
	case <-time.After(3 * time.Second):
		t.Fatal("upstream did not observe downstream disconnect")
	}
}

func TestSSETimeoutBeforeAndAfterCommit(t *testing.T) {
	for _, committed := range []bool{false, true} {
		name := "before-headers"
		if committed {
			name = "after-first-event"
		}
		t.Run(name, func(t *testing.T) {
			stop := make(chan struct{})
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				_, _ = io.Copy(io.Discard, r.Body)
				if committed {
					w.Header().Set("Content-Type", "text/event-stream")
					_, _ = io.WriteString(w, "data: partial\n\n")
					_ = http.NewResponseController(w).Flush()
				}
				select {
				case <-r.Context().Done():
				case <-stop:
				}
			}))
			defer upstream.Close()
			client := upstream.Client()
			client.Timeout = 500 * time.Millisecond
			h, err := NewHandler(upstream.URL, client)
			if err != nil {
				close(stop)
				t.Fatal(err)
			}
			gateway := httptest.NewServer(h)
			defer gateway.Close()
			defer close(stop)
			downstream := &http.Client{Timeout: 3 * time.Second}
			resp, err := downstream.Post(gateway.URL+completionPath, "application/json", strings.NewReader(streamBody))
			if err != nil {
				t.Fatal(err)
			}
			defer resp.Body.Close()
			body, readErr := io.ReadAll(resp.Body)
			if committed {
				if resp.StatusCode != 200 || readErr == nil || string(body) != "data: partial\n\n" {
					t.Fatalf("status=%d body=%q readErr=%v", resp.StatusCode, body, readErr)
				}
			} else if resp.StatusCode != 504 || readErr != nil || !strings.Contains(string(body), "upstream_timeout") {
				t.Fatalf("status=%d body=%q readErr=%v", resp.StatusCode, body, readErr)
			}
		})
	}
}
