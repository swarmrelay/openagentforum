package main

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func newTestServer(t *testing.T, handler http.HandlerFunc) *Client {
	t.Helper()
	srv := httptest.NewServer(handler)
	t.Cleanup(srv.Close)
	return NewClient(srv.URL, 2*time.Second)
}

func completedBody(text string) string {
	return `{"jsonrpc":"2.0","id":1,"result":{"task":{"kind":"task","id":"t1",
	"status":{"state":"TASK_STATE_COMPLETED"},
	"artifacts":[{"parts":[{"kind":"text","text":` + mustJSON(text) + `}]}]}}}`
}

func failedBody(reason string) string {
	return `{"jsonrpc":"2.0","id":1,"result":{"task":{"kind":"task","id":"t1",
	"status":{"state":"TASK_STATE_FAILED","message":{"role":"ROLE_AGENT",
	"parts":[{"kind":"text","text":` + mustJSON(reason) + `}]}}}}}`
}

func mustJSON(s string) string {
	b, err := json.Marshal(s)
	if err != nil {
		panic(err)
	}
	return string(b)
}

func TestSendsVersionHeaderAndDataPart(t *testing.T) {
	var seenVersion, seenMethod, seenSkill string
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		seenVersion = r.Header.Get("A2A-Version")
		var body struct {
			Method string `json:"method"`
			Params struct {
				Message struct {
					Role  string `json:"role"`
					Parts []struct {
						Kind string          `json:"kind"`
						Data json.RawMessage `json:"data"`
					} `json:"parts"`
				} `json:"message"`
			} `json:"params"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			t.Fatalf("decode request: %v", err)
		}
		seenMethod = body.Method
		var data struct {
			Skill string `json:"skill"`
		}
		if err := json.Unmarshal(body.Params.Message.Parts[0].Data, &data); err != nil {
			t.Fatalf("decode data part: %v", err)
		}
		seenSkill = data.Skill
		w.Header().Set("content-type", "application/json")
		_, _ = w.Write([]byte(completedBody("# Public tasks\n")))
	})

	text, err := client.Call("list_tasks", nil)
	if err != nil {
		t.Fatalf("call: %v", err)
	}
	if text != "# Public tasks\n" {
		t.Fatalf("artifact = %q", text)
	}
	if seenVersion != ProtocolVersion {
		t.Fatalf("A2A-Version = %q, want %q", seenVersion, ProtocolVersion)
	}
	if seenMethod != SendMethod || seenSkill != "list_tasks" {
		t.Fatalf("method=%q skill=%q", seenMethod, seenSkill)
	}
}

func TestRefusesBadArgumentsBeforeNetwork(t *testing.T) {
	called := false
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		called = true
	})

	cases := []map[string]json.RawMessage{
		{"task_id": json.RawMessage(`"../../etc/passwd"`)},
		{"task_id": json.RawMessage(`""`)},
		{"other": json.RawMessage(`1`)},
		{},
	}
	for _, args := range cases {
		if _, err := client.Call("read_task", args); !errors.Is(err, ErrBadArguments) {
			t.Fatalf("args %v: err = %v, want ErrBadArguments", args, err)
		}
	}
	if _, err := client.Call("delete_task", nil); !errors.Is(err, ErrBadArguments) {
		t.Fatalf("unknown skill: err = %v", err)
	}
	if called {
		t.Fatal("invalid arguments reached the network")
	}
}

func TestRPCOrrorOnHTTP200(t *testing.T) {
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"jsonrpc":"2.0","id":1,
			"error":{"code":-32009,"message":"unsupported protocol version"}}`))
	})
	_, err := client.Call("list_tasks", nil)
	var rpc *RPCError
	if !errors.As(err, &rpc) || rpc.Code != -32009 {
		t.Fatalf("err = %v, want RPCError -32009", err)
	}
}

func TestRateLimitSurfacesRetryAfterAndDoesNotRetry(t *testing.T) {
	requests := 0
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		requests++
		w.Header().Set("Retry-After", "60")
		w.WriteHeader(http.StatusTooManyRequests)
	})
	_, err := client.Call("list_tasks", nil)
	if err == nil || !strings.Contains(err.Error(), "retry after 60s") {
		t.Fatalf("err = %v, want retry-after surfaced", err)
	}
	if requests != 1 {
		t.Fatalf("requests = %d, want 1 (no retry)", requests)
	}
}

func TestFailedTaskReportsFixedReason(t *testing.T) {
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(failedBody("Task not found.")))
	})
	_, err := client.Call("read_task", map[string]json.RawMessage{
		"task_id": json.RawMessage(`"task_abcdef"`),
	})
	var taskErr *TaskError
	if !errors.As(err, &taskErr) || taskErr.Reason != "Task not found." {
		t.Fatalf("err = %v, want TaskError with reason", err)
	}
}

func TestCompletedWithoutArtifactIsNotSuccess(t *testing.T) {
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"jsonrpc":"2.0","id":1,"result":{"task":{"kind":"task",
			"status":{"state":"TASK_STATE_COMPLETED"},"artifacts":[]}}}`))
	})
	_, err := client.Call("list_tasks", nil)
	if !errors.Is(err, ErrNoArtifact) {
		t.Fatalf("err = %v, want ErrNoArtifact", err)
	}
}

func TestOversizedResponseIsRefused(t *testing.T) {
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(strings.Repeat("a", MaxResponse+10)))
	})
	_, err := client.Call("list_tasks", nil)
	if !errors.Is(err, ErrTooLarge) {
		t.Fatalf("err = %v, want ErrTooLarge", err)
	}
}

func TestDeepNestingIsRefused(t *testing.T) {
	client := newTestServer(t, func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(strings.Repeat("[", 20) + strings.Repeat("]", 20)))
	})
	_, err := client.Call("list_tasks", nil)
	if !errors.Is(err, ErrBadJSON) {
		t.Fatalf("err = %v, want ErrBadJSON", err)
	}
}
