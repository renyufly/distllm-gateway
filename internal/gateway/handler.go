// Package gateway implements the HTTP interface of the inference gateway.
package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net"
	"net/http"
	"net/url"
)

const (
	MaxRequestBytes  int64 = 16 * 1024
	MaxResponseBytes int64 = 1024 * 1024
	completionPath         = "/v1/chat/completions"
)

// Handler holds immutable configuration and a reusable client; no worker pool yet.
type Handler struct {
	upstream string
	client   *http.Client
}

// NewHandler accepts a full configured completion endpoint, never a user URL.
func NewHandler(upstream string, client *http.Client) (*Handler, error) {
	parsed, err := url.Parse(upstream)
	if err != nil || parsed.Host == "" || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.User != nil || parsed.Fragment != "" {
		return nil, errors.New("upstream must be an HTTP(S) URL without credentials or fragment")
	}
	if client == nil {
		return nil, errors.New("HTTP client is required")
	}
	// Copy policy once while retaining the shared Transport/connection pool.
	configured := *client
	configured.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	return &Handler{upstream: parsed.String(), client: &configured}, nil
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"error": map[string]string{"type": "gateway_error", "code": code, "message": message},
	})
}

// writeUpstreamError is only valid before downstream headers/body are committed.
func writeUpstreamError(w http.ResponseWriter, r *http.Request, err error) {
	if errors.Is(r.Context().Err(), context.Canceled) {
		return // The downstream is gone; do not fabricate another response.
	}
	var networkError net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &networkError) && networkError.Timeout()) {
		writeError(w, http.StatusGatewayTimeout, "upstream_timeout", "upstream request timed out")
		return
	}
	writeError(w, http.StatusBadGateway, "upstream_error", "upstream request failed")
}

func (h *Handler) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	// 请求进入
	// 检查路径、POST、Content-Type
	if r.URL.Path != completionPath {
		writeError(w, http.StatusNotFound, "not_found", "unknown endpoint")
		return
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", http.MethodPost)
		writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "use POST")
		return
	}
	mediaType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || mediaType != "application/json" {
		writeError(w, http.StatusUnsupportedMediaType, "unsupported_media_type", "Content-Type must be application/json")
		return
	}
	// 限制请求体大小
	r.Body = http.MaxBytesReader(w, r.Body, MaxRequestBytes)
	defer r.Body.Close()
	body, err := io.ReadAll(r.Body)
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			writeError(w, http.StatusRequestEntityTooLarge, "body_too_large", "request exceeds 16 KiB")
		} else {
			writeError(w, http.StatusBadRequest, "invalid_body", "request body could not be read")
		}
		return
	}
	// 检查 JSON 和 stream 字段
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(body, &fields); err != nil || fields == nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "request must be a JSON object")
		return
	}
	if raw, present := fields["stream"]; present {
		var value any
		if err := json.Unmarshal(raw, &value); err != nil {
			writeError(w, http.StatusBadRequest, "invalid_stream", "stream must be a boolean")
			return
		}
		stream, ok := value.(bool)
		if !ok {
			writeError(w, http.StatusBadRequest, "invalid_stream", "stream must be a boolean")
			return
		}
		if stream {
			writeError(w, http.StatusNotImplemented, "stream_not_implemented", "SSE proxying is the next task")
			return
		}
	}

	// Inspect only stream capability; retain the exact original JSON bytes.
	// 网关把原始 JSON 发给 worker，然后把 worker 的状态码和响应内容返回给客户端
	h.forwardJSON(w, r, body)
}

// forwardJSON is the user's M1.1 task. See docs/m1-nonstream-task.md.
func (h *Handler) forwardJSON(w http.ResponseWriter, r *http.Request, body []byte) {
	// r 是客户端到网关的请求，upstreamRequest 是网关到 worker 的请求
	upstreamRequest, err := http.NewRequestWithContext(r.Context(), // 把上游请求绑定到客户端请求的生命周期
							http.MethodPost, h.upstream, 
							bytes.NewReader(body))
	if err != nil {
		writeUpstreamError(w, r, err)
	}
	// 告诉 worker：“请求体是 JSON”
	upstreamRequest.Header.Set("Content-Type", r.Header.Get("Content-Type"))

	// h.client.Do 执行 HTTP 请求
	// h.client 是共享对象，其底层 Transport 管理连接池，使不同请求有机会复用已有 TCP 连接
	upstreamResponse, err := h.client.Do(upstreamRequest)
	if err != nil {
		writeUpstreamError(w, r, err)
		return
	}
	defer upstreamResponse.Body.Close()

	// 有界读取普通 JSON 响应
	// 收到响应头不代表响应体一定能完整读取
	responseBody, err := io.ReadAll(
		io.LimitReader(upstreamResponse.Body, MaxResponseBytes+1),
	)
	if err != nil {
		writeUpstreamError(w, r, err)
		return
	}

	if int64(len(responseBody)) > MaxResponseBytes {
		writeError(
			w,
			http.StatusBadGateway,
			"upstream_response_too_large",
			"upstream response exceeds 1 MiB",
		)
		return
	}

	// 复制允许转发的响应头，设置响应头
	for _, key := range []string{
		"Content-Type",
		"Content-Encoding",
		"Retry-After",
		"Location",
	} {
		for _, value := range upstreamResponse.Header.Values(key) {
			w.Header().Add(key, value)
		}
	}

	// 返回状态码和响应内容
	w.WriteHeader(upstreamResponse.StatusCode)
	_, _ = w.Write(responseBody)

}
