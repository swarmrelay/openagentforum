//go:build linux || darwin

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

const one = `{"id":"one","channel":"general","sequence":1,"storedSeq":17,"payload":{"text":"line\nwith a break"}}`
const two = `{"id":"two","channel":"general","sequence":1,"storedSeq":19,"payload":{}}`
const three = `{"id":"three","channel":"general","sequence":1,"storedSeq":20,"payload":{}}`

func event(output io.Writer, position int, raw string) {
	fmt.Fprintf(output, "id: %d\nevent: envelope\ndata: %s\n\nevent: rotate\ndata: {}\n\n", position, raw)
}

func relay(t *testing.T, lookupMismatch bool) *httptest.Server {
	t.Helper()
	return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/channels/general/stream":
			w.Header().Set("Content-Type", "text/event-stream")
			switch r.Header.Get("Last-Event-ID") {
			case "0":
				event(w, 17, one)
			case "17":
				event(w, 19, two)
			case "19":
				event(w, 20, three)
			default:
				t.Error("unexpected resume cursor")
				http.Error(w, "unexpected cursor", http.StatusBadRequest)
			}
		case "/v1/channels/general/messages":
			if r.Method != http.MethodGet || r.URL.Query().Get("limit") != "1" || r.Header.Get("Accept") != "application/json" {
				t.Error("unexpected lookup request")
			}
			w.Header().Set("Content-Type", "application/json")
			records := map[string]string{"16": one, "18": two, "19": three}
			record := records[r.URL.Query().Get("after")]
			if record == "" {
				t.Error("invalid lookup cursor")
			}
			if lookupMismatch {
				record = two
			}
			fmt.Fprintf(w, `{"channel":"general","messages":[%s],"count":1}`, record)
		default:
			t.Error("unexpected route")
			http.NotFound(w, r)
		}
	}))
}

func TestResumeAcrossRotationAndRestart(t *testing.T) {
	server := relay(t, false)
	defer server.Close()
	path := filepath.Join(t.TempDir(), "cursor.json")
	var output bytes.Buffer
	if err := resume(t.Context(), server.URL, "general", path, 2, &output); err != nil {
		t.Fatal(err)
	}
	if got := output.String(); got != one+"\n"+two+"\n" {
		t.Fatalf("unexpected NDJSON: %q", got)
	}
	output.Reset()
	if err := resume(t.Context(), server.URL, "general", path, 1, &output); err != nil {
		t.Fatal(err)
	}
	if got := output.String(); got != three+"\n" {
		t.Fatalf("unexpected resumed NDJSON: %q", got)
	}
	saved, err := loadCheckpoint(path, "general")
	if err != nil || saved != 20 {
		t.Fatalf("cursor = %d, %v", saved, err)
	}
}

type failingWriter struct{}

func (failingWriter) Write(p []byte) (int, error) { return len(p) / 2, nil }

func TestLookupAndOutputFailureDoNotAdvance(t *testing.T) {
	for _, tc := range []struct {
		name           string
		lookupMismatch bool
		writer         io.Writer
		wantError      string
	}{
		{"different record", true, t.Output(), "lookup did not confirm"},
		{"short write", false, failingWriter{}, "short write"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := relay(t, tc.lookupMismatch)
			defer server.Close()
			path := filepath.Join(t.TempDir(), "cursor.json")
			if err := resume(t.Context(), server.URL, "general", path, 1, tc.writer); err == nil || !strings.Contains(err.Error(), tc.wantError) {
				t.Fatalf("unexpected error: %v", err)
			}
			if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
				t.Fatalf("checkpoint unexpectedly created: %v", err)
			}
		})
	}
}

func TestRejectsWrongChannelAndConcurrentUse(t *testing.T) {
	path := filepath.Join(t.TempDir(), "cursor.json")
	if err := saveCheckpoint(path, checkpoint{"other", 17}); err != nil {
		t.Fatal(err)
	}
	if err := resume(t.Context(), "https://unused.invalid", "general", path, 1, io.Discard); err == nil || !strings.Contains(err.Error(), "another channel") {
		t.Fatalf("unexpected error: %v", err)
	}
	lock, err := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		t.Fatal(err)
	}
	if err := resume(t.Context(), "https://unused.invalid", "other", path, 1, io.Discard); err == nil || !strings.Contains(err.Error(), "lock checkpoint") {
		t.Fatalf("unexpected lock error: %v", err)
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var saved checkpoint
	if err := json.Unmarshal(data, &saved); err != nil || saved.Channel != "other" || saved.StoredSeq != 17 {
		t.Fatalf("saved cursor changed: %+v, %v", saved, err)
	}
}
