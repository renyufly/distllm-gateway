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
			h.forwardSSE(w, r, body)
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
		return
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

	// 有界读取普通 JSON 响应 (避免无限制地读取)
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

func (h *Handler) forwardSSE(
	w http.ResponseWriter,
	r *http.Request,
	body []byte,
) {
	// 创建请求
	upstreamRequest, err := http.NewRequestWithContext(r.Context(),
		http.MethodPost, h.upstream,
		bytes.NewReader(body))
	if err != nil {
		writeUpstreamError(w, r, err)
		return
	}
	// 设置要转发给worker的请求头
	upstreamRequest.Header.Set("Content-Type", r.Header.Get("Content-Type"))
	// 期望响应 SSE 事件流
	upstreamRequest.Header.Set("Accept", "text/event-stream")

	// h.client.Do 执行发送 HTTP 请求
	resp, err := h.client.Do(upstreamRequest)
	if err != nil {
		writeUpstreamError(w, r, err)
		return
	}
	defer resp.Body.Close()

	// 成功的 SSE 响应需要边生成边返回；
	// 错误响应通常是一段简短的 JSON，可以先读完再返回
	// 一个普通错误响应，没有逐段生成的需求。我们先有界读取错误体，再返回状态码和内容
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		responseBody, err := io.ReadAll(
			io.LimitReader(resp.Body, MaxResponseBytes+1),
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

		for _, key := range []string{
			"Content-Type",
			"Content-Encoding",
			"Retry-After",
			"Location",
		} {
			for _, value := range resp.Header.Values(key) {
				w.Header().Add(key, value)
			}
		}

		w.WriteHeader(resp.StatusCode)
		_, _ = w.Write(responseBody)
		return
	}

	// 成功响应 是 SSE
	mediaType, _, err := mime.ParseMediaType(
		resp.Header.Get("Content-Type"),
	)
	if err != nil || mediaType != "text/event-stream" {
		writeError(
			w,
			http.StatusBadGateway,
			"invalid_upstream_content_type",
			"upstream response must be text/event-stream",
		)
		return
	}

	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.WriteHeader(resp.StatusCode)

	controller := http.NewResponseController(w) // 创建响应控制器，用它执行 Flush()
	buffer := make([]byte, 32*1024)             // 分配一个 32 KiB 的字节缓冲区

	// for 表示不断重复，直到函数返回或中止
	for {
		n, readErr := resp.Body.Read(buffer) // 把上游数据填入 buffer

		// 先处理数据，因为 Read 可以同时返回 n > 0 和 EOF。
		if n > 0 {
			// n 是 这一次实际读到的字节数
			// n 后面的缓冲区空间可能是零值，也可能残留上一轮内容，不能发送
			written, writeErr := w.Write(buffer[:n])

			// 如果写入失败，或者实际写入字节数不等于预期，就中止响应
			if writeErr != nil || written != n {
				panic(http.ErrAbortHandler)
			}

			// 写完还要 Flush: Write 写入的数据可能暂留在 Go HTTP 服务的输出缓冲区
			if err := controller.Flush(); err != nil {
				panic(http.ErrAbortHandler)
			}
		}

		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				// io.EOF 表示上游响应体已经读完
				return
			}
			panic(http.ErrAbortHandler)
		}
	}

}
