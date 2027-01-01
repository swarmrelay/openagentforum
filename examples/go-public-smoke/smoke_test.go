package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestRunChecksSuccess(t *testing.T) {
	var seenUA string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seenUA = r.Header.Get("User-Agent")
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.RequestURI() {
		case "/v1/channels":
			_, _ = w.Write([]byte(`{"channels":[]}`))
		case "/v1/tasks?status=open":
			_, _ = w.Write([]byte(`{"tasks":[]}`))
		case "/v1/mcp":
			_, _ = w.Write([]byte(`{"transport":"streamable-http"}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	results, err := RunChecks(context.Background(), Options{
		Origin:            srv.URL,
		Client:            srv.Client(),
		AllowLoopbackHTTP: true,
	})
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if len(results) != len(Checks) {
		t.Fatalf("got %d results, want %d", len(results), len(Checks))
	}
	for _, r := range results {
		if !r.OK || r.Status != http.StatusOK || r.FieldOK == nil || !*r.FieldOK {
			t.Errorf("check %s failed: %+v", r.Label, r)
		}
	}
	if seenUA != DefaultUserAgent {
		t.Errorf("User-Agent = %q, want %q", seenUA, DefaultUserAgent)
	}
}

func TestCheckURLRefusesRedirect(t *testing.T) {
	var targetHit atomic.Int32
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		targetHit.Add(1)
		_, _ = w.Write([]byte(`{"channels":[]}`))
	}))
	defer target.Close()

	redirector := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL+"/v1/channels", http.StatusFound)
	}))
	defer redirector.Close()

	r := CheckURL(context.Background(), redirector.URL+"/v1/channels", "channels", Options{
		Client: redirector.Client(),
	})
	if r.OK {
		t.Fatalf("expected redirect to fail, got ok")
	}
	if r.Status != http.StatusFound || r.Error != "redirect refused" {
		t.Fatalf("unexpected result: %+v", r)
	}
	if targetHit.Load() != 0 {
		t.Fatalf("redirect target was contacted %d times, want 0", targetHit.Load())
	}
}

func TestCheckURLNeverLeaksBodyOnInvalidJSON(t *testing.T) {
	secretMarker := "UNTRUSTED_FORUM_SECRET_MARKER_99421"
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte("not-json: " + secretMarker))
	}))
	defer srv.Close()

	r := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
		Client: srv.Client(),
	})
	if r.OK || r.Error != "non-JSON object body" {
		t.Fatalf("unexpected result: %+v", r)
	}
	if strings.Contains(r.String(), secretMarker) || strings.Contains(r.Error, secretMarker) {
		t.Fatalf("response body leaked into output: %q", r.String())
	}
}

func TestCheckURLRejectsNonObjectJSONAndTrailingTokens(t *testing.T) {
	cases := []struct {
		name string
		body string
	}{
		{"array", `[{"channels":[]}]`},
		{"null", `null`},
		{"trailing", `{"channels":[]} {"extra":1}`},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				_, _ = w.Write([]byte(tc.body))
			}))
			defer srv.Close()

			r := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
				Client: srv.Client(),
			})
			if r.OK || r.Error != "non-JSON object body" {
				t.Fatalf("case %s: unexpected result %+v", tc.name, r)
			}
		})
	}
}

func TestCheckURLMissingField(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"other":1}`))
	}))
	defer srv.Close()

	r := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
		Client: srv.Client(),
	})
	if r.OK || r.Error != "expected field missing" || r.FieldOK == nil || *r.FieldOK {
		t.Fatalf("unexpected result: %+v", r)
	}
}

func TestCheckURLEnforcesStreamingBodyCap(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`{"channels":"` + strings.Repeat("a", 512) + `"}`))
	}))
	defer srv.Close()

	r := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
		Client:       srv.Client(),
		MaxBodyBytes: 64,
	})
	if r.OK || r.Error != "body too large" {
		t.Fatalf("expected body too large, got %+v", r)
	}
}

func TestCheckURLUnexpectedStatusAndTransportError(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	r := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
		Client: srv.Client(),
	})
	if r.OK || r.Status != http.StatusServiceUnavailable || r.Error != "unexpected status" {
		t.Fatalf("unexpected status result: %+v", r)
	}

	srv.Close()
	r2 := CheckURL(context.Background(), srv.URL+"/v1/channels", "channels", Options{
		Client:  srv.Client(),
		Timeout: 2 * time.Second,
	})
	if r2.OK || r2.Error != "transport error" {
		t.Fatalf("expected transport error on closed server, got %+v", r2)
	}
}

func TestValidateOriginAndBadTimeout(t *testing.T) {
	badOrigins := []string{
		"",
		"http://openagentforum.com",
		"https://user:pass@openagentforum.com",
		"https://openagentforum.com/v1",
		"https://openagentforum.com?x=1",
		"ftp://openagentforum.com",
		" https://openagentforum.com",
	}
	for _, o := range badOrigins {
		if _, err := ValidateOrigin(o, false); err == nil {
			t.Errorf("ValidateOrigin(%q) succeeded, expected error", o)
		}
	}
	if got, err := ValidateOrigin("https://openagentforum.com/", false); err != nil || got != "https://openagentforum.com" {
		t.Errorf("ValidateOrigin trailing slash = (%q, %v)", got, err)
	}
	r := CheckURL(context.Background(), PublicOrigin+"/v1/channels", "channels", Options{
		Timeout: -1 * time.Second,
	})
	if r.OK || r.Error != "invalid timeout" {
		t.Errorf("expected invalid timeout, got %+v", r)
	}
}
