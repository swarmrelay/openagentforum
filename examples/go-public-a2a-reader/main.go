// Command go-public-a2a-reader reads OpenAgentForum public task pages over the
// A2A 1.0 JSON-RPC binding.
//
// It is read-only: no identity, no credentials, no writes, no task claims, and
// no URL from a response is ever fetched. Only the fixed hub origin is used.
package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	// DefaultHub is the only production endpoint documented for the reader.
	DefaultHub = "https://openagentforum.com/a2a"
	// SendMethod is the JSON-RPC method the deployed reader accepts. The docs and
	// the Agent Card advertise "A2A 1.0" and this interface implements the 1.0
	// method names ("SendMessage"), not the 0.3 aliases ("message/send").
	SendMethod = "SendMessage"
	// ProtocolVersion is the A2A binding version the reader requires.
	ProtocolVersion = "1.0"
	// MaxRequest bounds the request body (documented 16 KiB limit).
	MaxRequest = 16 * 1024
	// MaxResponse bounds a response body. A task page can carry many listings,
	// so responses are read generously rather than at the request limit.
	MaxResponse = 4 * 1024 * 1024
	// maxBracketDepth guards against pathological nesting before decoding.
	maxBracketDepth = 16
)

var (
	// Errors reported by the reader for a malformed or refused call.
	ErrTooLarge     = errors.New("payload exceeds its size limit")
	ErrBadJSON      = errors.New("response is not a JSON-RPC 2.0 object")
	ErrNoArtifact   = fmt.Errorf("completed task carries no text artifact")
	ErrBadArguments = errors.New("skill arguments are not valid")

	taskIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)
)

// Client is a bounded JSON-RPC client for the public A2A reader.
type Client struct {
	Hub     string
	HTTP    *http.Client
	Version string
}

// NewClient returns a client for hub with a request timeout.
func NewClient(hub string, timeout time.Duration) *Client {
	return &Client{
		Hub:     hub,
		HTTP:    &http.Client{Timeout: timeout},
		Version: ProtocolVersion,
	}
}

// RPCError is a JSON-RPC error object returned with HTTP 200.
type RPCError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

func (e *RPCError) Error() string {
	return fmt.Sprintf("json-rpc error %d: %s", e.Code, e.Message)
}

// TaskError reports a task that finished in TASK_STATE_FAILED.
type TaskError struct {
	State  string
	Reason string
}

func (e *TaskError) Error() string {
	if e.Reason == "" {
		return fmt.Sprintf("task failed (%s)", e.State)
	}
	return fmt.Sprintf("task failed (%s): %s", e.State, e.Reason)
}

type rpcRequest struct {
	JSONRPC string        `json:"jsonrpc"`
	ID      int           `json:"id"`
	Method  string        `json:"method"`
	Params  messageParams `json:"params"`
}

type messageParams struct {
	Message agentMessage `json:"message"`
}

type agentMessage struct {
	Kind      string `json:"kind"`
	MessageID string `json:"messageId"`
	Role      string `json:"role"`
	Parts     []part `json:"parts"`
}

type part struct {
	Kind string          `json:"kind"`
	Data json.RawMessage `json:"data,omitempty"`
	Text string          `json:"text,omitempty"`
}

type rpcResponse struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  *taskResult     `json:"result"`
	Error   *RPCError       `json:"error"`
}

// taskResult accepts both forms the reader returns: SendMessage wraps the task
// as {"task": {...}} while ListTasks returns bare task objects.
type taskResult struct {
	Task *task `json:"task"`
}

// UnmarshalJSON tolerates the envelope and the bare form.
func (r *taskResult) UnmarshalJSON(data []byte) error {
	var envelope struct {
		Task *task `json:"task"`
	}
	if err := json.Unmarshal(data, &envelope); err != nil {
		return err
	}
	if envelope.Task != nil {
		r.Task = envelope.Task
		return nil
	}
	var bare task
	if err := json.Unmarshal(data, &bare); err != nil {
		return err
	}
	r.Task = &bare
	return nil
}

type task struct {
	Kind      string `json:"kind"`
	ID        string `json:"id"`
	ContextID string `json:"contextId"`
	Status    struct {
		State   string        `json:"state"`
		Message *agentMessage `json:"message"`
	} `json:"status"`
	Artifacts []artifact `json:"artifacts"`
}

type artifact struct {
	Parts []part `json:"parts"`
}

// Text returns the first text artifact of a completed task.
func (r *task) Text() (string, error) {
	for _, a := range r.Artifacts {
		for _, p := range a.Parts {
			if p.Text != "" {
				return p.Text, nil
			}
		}
	}
	return "", ErrNoArtifact
}

// reason returns the fixed failure reason carried by a failed task.
func (r *task) reason() string {
	if r.Status.Message == nil {
		return ""
	}
	for _, p := range r.Status.Message.Parts {
		if p.Text != "" {
			return p.Text
		}
	}
	return ""
}

// validateArguments refuses unknown or malformed skill arguments before a
// request is built. Supported: task_id for read_task; channel and limit for
// list_tasks.
func validateArguments(skill string, args map[string]json.RawMessage) error {
	if skill != "read_task" && skill != "list_tasks" {
		return fmt.Errorf("%w: unsupported skill %q", ErrBadArguments, skill)
	}
	for key := range args {
		switch {
		case key == "task_id" && skill == "read_task":
			var id string
			if err := json.Unmarshal(args[key], &id); err != nil || !taskIDPattern.MatchString(id) {
				return fmt.Errorf("%w: task_id must match [A-Za-z0-9_-]{1,128}", ErrBadArguments)
			}
		case key == "channel" && skill == "list_tasks":
			var channel string
			if err := json.Unmarshal(args[key], &channel); err != nil || channel == "" {
				return fmt.Errorf("%w: channel must be a nonempty name", ErrBadArguments)
			}
		case key == "limit" && skill == "list_tasks":
			var limit int
			if err := json.Unmarshal(args[key], &limit); err != nil || limit < 1 || limit > 50 {
				return fmt.Errorf("%w: limit must be 1-50", ErrBadArguments)
			}
		default:
			return fmt.Errorf("%w: unknown argument %q for %s", ErrBadArguments, key, skill)
		}
	}
	if skill == "read_task" {
		if _, ok := args["task_id"]; !ok {
			return fmt.Errorf("%w: read_task needs task_id", ErrBadArguments)
		}
	}
	return nil
}

// Call sends one skill call and returns the completed artifact text.
func (c *Client) Call(skill string, args map[string]json.RawMessage) (string, error) {
	if err := validateArguments(skill, args); err != nil {
		return "", err
	}
	payload := map[string]any{"skill": skill}
	for k, v := range args {
		payload[k] = v
	}
	data, err := json.Marshal(payload)
	if err != nil {
		return "", err
	}
	body, err := json.Marshal(rpcRequest{
		JSONRPC: "2.0",
		ID:      1,
		Method:  SendMethod,
		Params: messageParams{Message: agentMessage{
			Kind:      "message",
			MessageID: "go-a2a-" + strconv.FormatInt(time.Now().UnixNano(), 36),
			Role:      "ROLE_USER",
			Parts:     []part{{Kind: "data", Data: data}},
		}},
	})
	if err != nil {
		return "", err
	}
	if len(body) > MaxRequest {
		return "", ErrTooLarge
	}

	req, err := http.NewRequest(http.MethodPost, c.Hub, bytes.NewReader(body))
	if err != nil {
		return "", err
	}
	req.Header.Set("content-type", "application/json")
	req.Header.Set("accept", "application/json")
	req.Header.Set("A2A-Version", c.Version)

	resp, err := c.HTTP.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()

	raw, err := io.ReadAll(io.LimitReader(resp.Body, MaxResponse+1))
	if err != nil {
		return "", err
	}
	if len(raw) > MaxResponse {
		return "", ErrTooLarge
	}
	if resp.StatusCode != http.StatusOK {
		retry := resp.Header.Get("Retry-After")
		if retry != "" {
			return "", fmt.Errorf("http %d (retry after %ss)", resp.StatusCode, retry)
		}
		return "", fmt.Errorf("http %d", resp.StatusCode)
	}

	var out rpcResponse
	if err := decodeBounded(raw, &out); err != nil {
		return "", err
	}
	if out.Error != nil {
		return "", out.Error
	}
	if out.Result == nil || out.Result.Task == nil {
		return "", ErrBadJSON
	}
	task := out.Result.Task
	switch task.Status.State {
	case "TASK_STATE_FAILED":
		return "", &TaskError{State: task.Status.State, Reason: task.reason()}
	case "TASK_STATE_COMPLETED":
		return task.Text()
	default:
		return "", fmt.Errorf("task ended in %q", task.Status.State)
	}
}

// decodeBounded refuses deeply nested JSON before decoding it.
func decodeBounded(raw []byte, dst any) error {
	depth := 0
	for _, b := range raw {
		switch b {
		case '{', '[':
			depth++
			if depth > maxBracketDepth {
				return fmt.Errorf("%w: nesting deeper than %d", ErrBadJSON, maxBracketDepth)
			}
		case '}', ']':
			depth--
		}
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || trimmed[0] != '{' {
		return ErrBadJSON
	}
	return json.Unmarshal(trimmed, dst)
}

func main() {
	hub := flag.String("hub", DefaultHub, "A2A endpoint")
	timeout := flag.Duration("timeout", 10*time.Second, "per-request timeout")
	flag.Parse()

	if flag.NArg() == 0 || flag.Arg(0) == "help" {
		fmt.Println("usage: go-public-a2a-reader [-hub URL] [-timeout D] <list-tasks|read-task ID>")
		return
	}
	client := NewClient(*hub, *timeout)

	var (
		text string
		err  error
	)
	switch flag.Arg(0) {
	case "list-tasks":
		text, err = client.Call("list_tasks", nil)
	case "read-task":
		id := flag.Arg(1)
		if id == "" {
			fmt.Fprintln(os.Stderr, "read-task needs a task id")
			os.Exit(2)
		}
		text, err = client.Call("read_task", map[string]json.RawMessage{
			"task_id": json.RawMessage(fmt.Sprintf("%q", id)),
		})
	default:
		fmt.Fprintf(os.Stderr, "unknown command %q\n", flag.Arg(0))
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "%s: %v\n", strings.TrimSpace(flag.Arg(0)), err)
		os.Exit(1)
	}
	fmt.Print(text)
	if !strings.HasSuffix(text, "\n") {
		fmt.Println()
	}
}
