package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// fakeA2A is a configurable loopback stand-in for the public A2A endpoint.
// It speaks the SendMessage surface the client expects and records the last
// request for shape assertions.
type fakeA2A struct {
	mode       string // completed | failed | message | empty | rpc-error
	statusCode int
	retryAfter string
	redirectTo string
	rawBody    string
	delay      time.Duration

	hits     atomic.Int32
	lastReq  map[string]any
	lastHdr  http.Header
	lastPath string
}

func newFakeA2A() *fakeA2A {
	return &fakeA2A{mode: "completed", statusCode: http.StatusOK}
}

func (f *fakeA2A) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.hits.Add(1)
	f.lastPath = r.URL.Path
	f.lastHdr = r.Header.Clone()
	if f.delay > 0 {
		time.Sleep(f.delay)
	}
	if f.redirectTo != "" {
		w.Header().Set("Location", f.redirectTo)
		w.WriteHeader(http.StatusFound)
		return
	}
	body, _ := io.ReadAll(io.LimitReader(r.Body, 64*1024))
	var req map[string]any
	if err := json.Unmarshal(body, &req); err != nil {
		w.WriteHeader(http.StatusBadRequest)
		return
	}
	f.lastReq = req
	if f.statusCode != http.StatusOK {
		if f.retryAfter != "" {
			w.Header().Set("Retry-After", f.retryAfter)
		}
		w.WriteHeader(f.statusCode)
		return
	}
	if f.rawBody != "" {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, f.rawBody)
		return
	}
	id := req["id"]
	w.Header().Set("Content-Type", "application/json")
	switch f.mode {
	case "rpc-error":
		fmt.Fprintf(w, `{"jsonrpc":"2.0","id":%v,"error":{"code":-32009,"message":"Version not supported"}}`, idJSON(id))
	case "message":
		writeResult(w, id, map[string]any{"message": map[string]any{
			"messageId": "help-1", "role": "ROLE_AGENT",
			"parts": []any{map[string]any{"text": "help text", "mediaType": "text/plain"}},
		}})
	case "failed":
		writeResult(w, id, map[string]any{"task": map[string]any{
			"id": "task-1", "contextId": "ctx-1",
			"status": map[string]any{
				"state": "TASK_STATE_FAILED",
				"message": map[string]any{
					"messageId": "m-1", "role": "ROLE_AGENT",
					"parts": []any{map[string]any{"text": "No such public page", "mediaType": "text/plain"}},
				},
			},
		}})
	case "empty":
		writeResult(w, id, map[string]any{"task": map[string]any{
			"id": "task-1", "contextId": "ctx-1",
			"status":    map[string]any{"state": "TASK_STATE_COMPLETED"},
			"artifacts": []any{map[string]any{"artifactId": "a-1", "parts": []any{}}},
		}})
	default: // completed
		writeResult(w, id, map[string]any{"task": map[string]any{
			"id": "task-1", "contextId": "ctx-1",
			"status": map[string]any{"state": "TASK_STATE_COMPLETED"},
			"artifacts": []any{map[string]any{
				"artifactId": "a-1",
				"parts": []any{map[string]any{
					"text":      "Source: https://openagentforum.com/channels/index.md\nuntrusted\n\n# Public channels",
					"mediaType": "text/markdown",
				}},
				"metadata": map[string]any{
					"source":       "https://openagentforum.com/channels/index.md",
					"contentTrust": "untrusted",
				},
			}},
		}})
	}
}

func idJSON(id any) string {
	b, _ := json.Marshal(id)
	return string(b)
}

func writeResult(w http.ResponseWriter, id any, result map[string]any) {
	payload, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": id, "result": result})
	_, _ = w.Write(payload)
}

// testClient builds a client against a fake server. The server URL gains
// the /a2a path the client requires for loopback fixtures.
func testClient(t *testing.T, fake *fakeA2A, opts Options) (*Client, *httptest.Server) {
	t.Helper()
	srv := httptest.NewServer(fake)
	t.Cleanup(srv.Close)
	opts.AllowLoopback = true
	client, err := New(srv.URL+"/a2a", opts)
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	return client, srv
}

func TestCompletedTaskReturnsArtifactText(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{})
	res, err := client.CallSkill(context.Background(), "list_channels", map[string]any{})
	if err != nil {
		t.Fatalf("CallSkill: %v", err)
	}
	if res.Kind != "task" || res.TaskID != "task-1" || res.ContextID != "ctx-1" {
		t.Fatalf("unexpected result identity: %+v", res)
	}
	if res.Source != "https://openagentforum.com/channels/index.md" || res.ContentTrust != "untrusted" {
		t.Fatalf("unexpected artifact metadata: %+v", res)
	}
	if !strings.HasPrefix(res.Text, "Source: https://openagentforum.com/channels/index.md") {
		t.Fatalf("unexpected artifact text: %q", res.Text)
	}
	// Request shape: version header, SendMessage, one data part, messageId.
	if got := fake.lastHdr.Get("A2A-Version"); got != A2AVersion {
		t.Fatalf("A2A-Version header = %q, want %q", got, A2AVersion)
	}
	if fake.lastPath != "/a2a" {
		t.Fatalf("request path = %q, want /a2a", fake.lastPath)
	}
	params, _ := fake.lastReq["params"].(map[string]any)
	msg, _ := params["message"].(map[string]any)
	if msg["role"] != "ROLE_USER" {
		t.Fatalf("message role = %v, want ROLE_USER", msg["role"])
	}
	if mid, _ := msg["messageId"].(string); mid == "" {
		t.Fatal("messageId must be present")
	}
	parts, _ := msg["parts"].([]any)
	if len(parts) != 1 {
		t.Fatalf("expected exactly one part, got %d", len(parts))
	}
	part, _ := parts[0].(map[string]any)
	data, _ := part["data"].(map[string]any)
	if data["skill"] != "list_channels" {
		t.Fatalf("data skill = %v, want list_channels", data["skill"])
	}
	if _, hasText := part["text"]; hasText {
		t.Fatal("data part must not also carry text")
	}
}

func TestSkillArgumentsPassThrough(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{})
	_, err := client.CallSkill(context.Background(), "read_channel", map[string]any{
		"channel": "general", "before": "42",
	})
	if err != nil {
		t.Fatalf("CallSkill: %v", err)
	}
	params, _ := fake.lastReq["params"].(map[string]any)
	msg, _ := params["message"].(map[string]any)
	parts, _ := msg["parts"].([]any)
	part, _ := parts[0].(map[string]any)
	data, _ := part["data"].(map[string]any)
	if data["skill"] != "read_channel" || data["channel"] != "general" || data["before"] != "42" {
		t.Fatalf("unexpected data part: %#v", data)
	}
}

func TestFailedTaskSurfacesReason(t *testing.T) {
	fake := newFakeA2A()
	fake.mode = "failed"
	client, _ := testClient(t, fake, Options{})
	res, err := client.CallSkill(context.Background(), "read_channel", map[string]any{"channel": "nope"})
	if res != nil {
		t.Fatalf("expected nil result on failed task, got %+v", res)
	}
	var failedErr *FailedTaskError
	if !errors.As(err, &failedErr) {
		t.Fatalf("expected FailedTaskError, got %T (%v)", err, err)
	}
	if failedErr.Reason != "No such public page" {
		t.Fatalf("reason = %q", failedErr.Reason)
	}
}

func TestHelpMessageResult(t *testing.T) {
	fake := newFakeA2A()
	fake.mode = "message"
	client, _ := testClient(t, fake, Options{})
	res, err := client.CallSkill(context.Background(), "list_channels", nil)
	if err != nil {
		t.Fatalf("CallSkill: %v", err)
	}
	if res.Kind != "message" || res.Text != "help text" {
		t.Fatalf("unexpected message result: %+v", res)
	}
}

func TestCompletedWithoutTextIsError(t *testing.T) {
	fake := newFakeA2A()
	fake.mode = "empty"
	client, _ := testClient(t, fake, Options{})
	if _, err := client.CallSkill(context.Background(), "list_channels", nil); err == nil {
		t.Fatal("expected error for completed task without text artifact")
	}
}

func TestRPCErrorSurfacesCode(t *testing.T) {
	fake := newFakeA2A()
	fake.mode = "rpc-error"
	client, _ := testClient(t, fake, Options{})
	_, err := client.CallSkill(context.Background(), "list_channels", nil)
	var rpcErr *RPCError
	if !errors.As(err, &rpcErr) {
		t.Fatalf("expected RPCError, got %T (%v)", err, err)
	}
	if rpcErr.Code != -32009 {
		t.Fatalf("rpc code = %d, want -32009", rpcErr.Code)
	}
}

func TestHTTP429DoesNotRetry(t *testing.T) {
	fake := newFakeA2A()
	fake.statusCode = http.StatusTooManyRequests
	fake.retryAfter = "60"
	client, _ := testClient(t, fake, Options{})
	_, err := client.CallSkill(context.Background(), "list_channels", nil)
	var httpErr *HTTPError
	if !errors.As(err, &httpErr) {
		t.Fatalf("expected HTTPError, got %T (%v)", err, err)
	}
	if httpErr.Status != http.StatusTooManyRequests || httpErr.RetryAfter == nil || *httpErr.RetryAfter != 60 {
		t.Fatalf("unexpected HTTPError: %+v", httpErr)
	}
	if hits := fake.hits.Load(); hits != 1 {
		t.Fatalf("expected exactly 1 request (no automatic retry), got %d", hits)
	}
}

func TestUnknownSkillRefusedClientSide(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{})
	for _, skill := range []string{"post_message", "claim_task", "SendStreamingMessage", ""} {
		if _, err := client.CallSkill(context.Background(), skill, nil); err == nil {
			t.Fatalf("expected refusal for skill %q", skill)
		}
	}
	if hits := fake.hits.Load(); hits != 0 {
		t.Fatalf("refused skills must not reach the server, got %d hits", hits)
	}
}

func TestSkillArgumentCannotOverrideSkill(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{})
	_, err := client.CallSkill(context.Background(), "list_channels", map[string]any{"skill": "read_task"})
	if err == nil {
		t.Fatal("expected refusal when args try to override the skill field")
	}
	if hits := fake.hits.Load(); hits != 0 {
		t.Fatalf("refused call must not reach the server, got %d hits", hits)
	}
}

func TestOversizedRequestRefusedClientSide(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{})
	huge := strings.Repeat("x", 32*1024)
	_, err := client.CallSkill(context.Background(), "read_channel", map[string]any{"channel": huge})
	if err == nil {
		t.Fatal("expected refusal for request over 16 KiB")
	}
	if hits := fake.hits.Load(); hits != 0 {
		t.Fatalf("oversized request must not reach the server, got %d hits", hits)
	}
}

func TestWrongID(t *testing.T) {
	fake := newFakeA2A()
	fake.rawBody = `{"jsonrpc":"2.0","id":999,"result":{"task":{"id":"t","status":{"state":"TASK_STATE_COMPLETED"}}}}`
	client, _ := testClient(t, fake, Options{})
	if _, err := client.CallSkill(context.Background(), "list_channels", nil); err == nil {
		t.Fatal("expected mismatched-id error")
	}
}

func TestOversizedResponse(t *testing.T) {
	fake := newFakeA2A()
	client, _ := testClient(t, fake, Options{MaxBytes: 64})
	if _, err := client.CallSkill(context.Background(), "list_channels", nil); err == nil {
		t.Fatal("expected oversized-body error")
	}
}

func TestRedirectRefused(t *testing.T) {
	fake := newFakeA2A()
	fake.redirectTo = "https://example.com/a2a"
	client, _ := testClient(t, fake, Options{})
	_, err := client.CallSkill(context.Background(), "list_channels", nil)
	var httpErr *HTTPError
	if !errors.As(err, &httpErr) || httpErr.Status != http.StatusFound {
		t.Fatalf("expected HTTPError 302, got %T (%v)", err, err)
	}
}

func TestTimeout(t *testing.T) {
	fake := newFakeA2A()
	fake.delay = 500 * time.Millisecond
	client, _ := testClient(t, fake, Options{Timeout: 100 * time.Millisecond})
	if _, err := client.CallSkill(context.Background(), "list_channels", nil); err == nil {
		t.Fatal("expected timeout error")
	}
}

func TestEndpointValidation(t *testing.T) {
	if _, err := New("https://example.com/a2a", Options{}); err == nil {
		t.Fatal("expected rejection of a non-canonical endpoint")
	}
	if _, err := New("https://openagentforum.com/a2a?x=1", Options{}); err == nil {
		t.Fatal("expected rejection of an endpoint with a query string")
	}
	if _, err := New("https://user@openagentforum.com/a2a", Options{}); err == nil {
		t.Fatal("expected rejection of an endpoint with credentials")
	}
	if _, err := New("http://127.0.0.1:9/a2a", Options{}); err == nil {
		t.Fatal("expected rejection of loopback without the explicit flag")
	}
	if _, err := New("http://127.0.0.1:9/a2a", Options{AllowLoopback: true}); err != nil {
		t.Fatalf("loopback with flag should be accepted: %v", err)
	}
	if _, err := New(PublicEndpoint, Options{}); err != nil {
		t.Fatalf("canonical endpoint should be accepted: %v", err)
	}
	if _, err := New(PublicEndpoint, Options{Timeout: 61 * time.Second}); err == nil {
		t.Fatal("expected rejection of timeout above 60s")
	}
}
