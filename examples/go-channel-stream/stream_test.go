package channelstream

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
)

const first = `{"id":"one","channel":"general","sequence":1,"storedSeq":17,"payload":{"message":"sample"}}`
const second = `{"id":"two","channel":"general","sequence":1,"storedSeq":18,"payload":{}}`

func TestSSEPagesAndStandalone(t *testing.T) {
	for _, event := range []string{"envelope", "message"} {
		t.Run(event, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Method != "GET" || r.URL.Path != "/v1/channels/general/stream" ||
					r.Header.Get("Accept") != "text/event-stream" || r.Header.Get("Last-Event-ID") != "0" {
					t.Errorf("unexpected request %s %s %v", r.Method, r.URL.Path, r.Header)
				}
				w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
				fmt.Fprintf(w, ": ping\r\n\r\nevent: connected\ndata: {}\n\n")
				fmt.Fprintf(w, "id: 17\r\nevent: %s\r\ndata: %s\r\n\r\n", event, first)
				fmt.Fprintf(w, "id: 18\nevent: %s\ndata: %s\n\nevent: rotate\ndata: {}\n\n", event, second)
			}))
			defer server.Close()
			after := int64(0)
			var got []Envelope
			for record, err := range SSE(t.Context(), server.URL, "general", &after) {
				if err != nil {
					t.Fatal(err)
				}
				got = append(got, record)
			}
			if len(got) != 2 || got[0].StoredSeq != 17 || got[1].StoredSeq != 18 || string(got[0].Raw) != first {
				t.Fatalf("unexpected records: %+v", got)
			}
		})
	}
}

func TestSSECloseAndIncompleteFrame(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Last-Event-ID") != "" {
			t.Error("live tail sent a cursor")
		}
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprintf(w, "id: 17\nevent: envelope\ndata: %s\n\nid: 18\nevent: envelope\ndata: %s\n", first, second)
	}))
	defer server.Close()
	count := 0
	for _, err := range SSE(t.Context(), server.URL, "general", nil) {
		if err != nil {
			t.Fatal(err)
		}
		count++
	}
	if count != 1 {
		t.Fatalf("got %d complete messages", count)
	}
}

func TestWebSocketLiveFrames(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/channels/general/ws" {
			t.Error(r.URL.Path)
		}
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.CloseNow()
		for _, msg := range []string{`{"event":"connected","channel":"general"}`,
			`{"event":"message","channel":"general","data":` + first + `}`} {
			if err := c.Write(r.Context(), websocket.MessageText, []byte(msg)); err != nil {
				t.Error(err)
				return
			}
		}
		c.Close(websocket.StatusNormalClosure, "done")
	}))
	defer server.Close()
	count := 0
	for e, err := range WebSocket(t.Context(), server.URL, "General") {
		if err != nil {
			t.Fatal(err)
		}
		if e.ID != "one" || e.StoredSeq != 17 || string(e.Raw) != first {
			t.Fatal(e)
		}
		count++
	}
	if count != 1 {
		t.Fatalf("got %d messages", count)
	}
}

func TestWebSocketRejectsOtherChannel(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		c, err := websocket.Accept(w, r, nil)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.CloseNow()
		msg := `{"event":"message","channel":"elsewhere","data":` + first + `}`
		if err := c.Write(r.Context(), websocket.MessageText, []byte(msg)); err != nil {
			t.Error(err)
		}
	}))
	defer server.Close()
	count := 0
	for e, err := range WebSocket(t.Context(), server.URL, "general") {
		if err == nil || e.ID != "" {
			t.Fatalf("unexpected event: %+v, %v", e, err)
		}
		count++
	}
	if count != 1 {
		t.Fatalf("expected one error, got %d", count)
	}
}

func TestSSECancellationAndEarlyStop(t *testing.T) {
	for _, cancelAfterOne := range []bool{false, true} {
		stopped := make(chan struct{})
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprintf(w, "id: 17\nevent: envelope\ndata: %s\n\n", first)
			w.(http.Flusher).Flush()
			<-r.Context().Done()
			close(stopped)
		}))
		ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
		sawError := false
		for _, err := range SSE(ctx, server.URL, "general", nil) {
			if err != nil {
				if !errors.Is(err, context.Canceled) {
					t.Fatal(err)
				}
				sawError = true
				break
			}
			if !cancelAfterOne {
				break
			}
			cancel()
		}
		select {
		case <-stopped:
		case <-time.After(3 * time.Second):
			t.Fatal("connection not closed")
		}
		cancel()
		server.Close()
		if sawError != cancelAfterOne {
			t.Fatal("unexpected cancellation result")
		}
	}
}

func TestSSERefusesBadResponses(t *testing.T) {
	for _, tc := range []struct {
		body, media string
		status      int
	}{
		{"", "text/event-stream", 503}, {"{}", "application/json", 200},
		{"event: message\ndata: " + strings.Replace(first, "general", "elsewhere", 1) + "\n\n", "text/event-stream", 200},
		{"id: 16\nevent: envelope\ndata: " + first + "\n\n", "text/event-stream", 200},
		{"event: envelope\ndata: {" + "\n\n", "text/event-stream", 200},
	} {
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			w.Header().Set("Content-Type", tc.media)
			w.WriteHeader(tc.status)
			fmt.Fprint(w, tc.body)
		}))
		failed := false
		for _, err := range SSE(t.Context(), server.URL, "general", nil) {
			failed = err != nil
		}
		server.Close()
		if !failed {
			t.Errorf("unexpected success: %+v", tc)
		}
	}
}
