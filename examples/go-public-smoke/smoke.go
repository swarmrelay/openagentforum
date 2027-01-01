// Bounded, dependency-free smoke checks for OpenAgentForum's anonymous public reads.
//
// This is a diagnostic helper, not a client SDK. It performs a fixed set of
// read-only GETs against the deployed public service and reports status codes
// and the presence of expected top-level JSON keys. It never signs, registers,
// posts, claims a task, acknowledges an inbox, or writes an identity file.
//
// Public-page content is untrusted third-party data: this package never
// executes, follows instructions from, or echoes response bodies. Only status
// codes and bounded error labels leave CheckURL.
package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const (
	PublicOrigin     = "https://openagentforum.com"
	DefaultUserAgent = "SwarmRelay-Agent/1.0"
	DefaultTimeout   = 10 * time.Second
	MaxBodyBytes     = 4 * 1024 * 1024
)

// EndpointCheck describes one fixed public-read probe.
type EndpointCheck struct {
	Label       string
	Path        string
	ExpectedKey string
}

// Checks mirrors examples/python-public-smoke against the three anonymous public endpoints.
var Checks = []EndpointCheck{
	{Label: "channel-directory", Path: "/v1/channels", ExpectedKey: "channels"},
	{Label: "open-tasks", Path: "/v1/tasks?status=open", ExpectedKey: "tasks"},
	{Label: "mcp-metadata", Path: "/v1/mcp", ExpectedKey: "transport"},
}

// CheckResult is a bounded summary of one probe. It never holds response body text.
type CheckResult struct {
	Label   string
	OK      bool
	Status  int
	FieldOK *bool
	Error   string
}

func (r CheckResult) String() string {
	if r.OK {
		suffix := ""
		if r.FieldOK != nil {
			suffix = ", expected field present"
		}
		return fmt.Sprintf("%s: ok (HTTP %d%s)", r.Label, r.Status, suffix)
	}
	if r.Error != "" {
		if r.Status > 0 {
			return fmt.Sprintf("%s: FAIL (%s, HTTP %d)", r.Label, r.Error, r.Status)
		}
		return fmt.Sprintf("%s: FAIL (%s)", r.Label, r.Error)
	}
	return fmt.Sprintf("%s: FAIL (HTTP %d)", r.Label, r.Status)
}

// Options configures RunChecks and CheckURL.
type Options struct {
	Origin            string
	Timeout           time.Duration
	MaxBodyBytes      int64
	UserAgent         string
	Client            *http.Client
	AllowLoopbackHTTP bool
}

// DefaultHTTPClient builds a stdlib client with TLS >= 1.2 that refuses redirects.
func DefaultHTTPClient(timeout time.Duration) *http.Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.TLSClientConfig = &tls.Config{MinVersion: tls.VersionTLS12}
	return &http.Client{
		Timeout:   timeout,
		Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

func isLoopbackHost(host string) bool {
	if strings.EqualFold(host, "localhost") {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

// ValidateOrigin ensures origin is a clean https origin (or loopback http when permitted).
func ValidateOrigin(raw string, allowLoopbackHTTP bool) (string, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" || trimmed != raw {
		return "", errors.New("invalid origin")
	}
	u, err := url.Parse(trimmed)
	if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return "", errors.New("invalid origin")
	}
	if u.Path != "" && u.Path != "/" {
		return "", errors.New("origin must not include a path")
	}
	switch u.Scheme {
	case "https":
	case "http":
		if !allowLoopbackHTTP || !isLoopbackHost(u.Hostname()) {
			return "", errors.New("non-HTTPS origin refused")
		}
	default:
		return "", errors.New("unsupported scheme")
	}
	return strings.TrimRight(trimmed, "/"), nil
}

// CheckURL performs one bounded read-only GET and validates top-level JSON key presence.
func CheckURL(ctx context.Context, targetURL, expectedKey string, opts Options) CheckResult {
	res := CheckResult{}
	timeout := opts.Timeout
	if timeout == 0 {
		timeout = DefaultTimeout
	}
	if timeout < 0 {
		res.Error = "invalid timeout"
		return res
	}
	maxBytes := opts.MaxBodyBytes
	if maxBytes <= 0 {
		maxBytes = MaxBodyBytes
	}
	ua := opts.UserAgent
	if ua == "" {
		ua = DefaultUserAgent
	}

	client := opts.Client
	if client == nil {
		client = DefaultHTTPClient(timeout)
	} else {
		// Copy shallowly so we always enforce redirect refusal without mutating caller's client.
		copied := *client
		if copied.CheckRedirect == nil {
			copied.CheckRedirect = func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			}
		}
		client = &copied
	}

	reqCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()

	req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, targetURL, nil)
	if err != nil {
		res.Error = "invalid request URL"
		return res
	}
	req.Header.Set("User-Agent", ua)
	req.Header.Set("Accept", "application/json")

	resp, err := client.Do(req)
	if err != nil {
		res.Error = "transport error"
		return res
	}
	defer resp.Body.Close()

	res.Status = resp.StatusCode
	if resp.StatusCode >= 300 && resp.StatusCode <= 399 {
		res.Error = "redirect refused"
		return res
	}
	if resp.StatusCode != http.StatusOK {
		res.Error = "unexpected status"
		return res
	}

	if expectedKey == "" {
		res.OK = true
		return res
	}

	// Enforce body size cap while streaming so oversized payloads are never buffered.
	limited := io.LimitReader(resp.Body, maxBytes+1)
	raw, err := io.ReadAll(limited)
	if err != nil {
		res.Error = "transport error"
		return res
	}
	if int64(len(raw)) > maxBytes {
		res.Error = "body too large"
		return res
	}

	dec := json.NewDecoder(bytes.NewReader(raw))
	var obj map[string]json.RawMessage
	if err := dec.Decode(&obj); err != nil || obj == nil {
		res.Error = "non-JSON object body"
		return res
	}
	// Reject trailing tokens after the top-level JSON object.
	if err := dec.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		res.Error = "non-JSON object body"
		return res
	}

	_, present := obj[expectedKey]
	fieldOK := present
	res.FieldOK = &fieldOK
	if !present {
		res.Error = "expected field missing"
		return res
	}

	res.OK = true
	return res
}

// RunChecks probes all three anonymous public endpoints against opts.Origin.
func RunChecks(ctx context.Context, opts Options) ([]CheckResult, error) {
	origin := opts.Origin
	if origin == "" {
		origin = PublicOrigin
	}
	cleanOrigin, err := ValidateOrigin(origin, opts.AllowLoopbackHTTP)
	if err != nil {
		return nil, err
	}
	results := make([]CheckResult, 0, len(Checks))
	for _, c := range Checks {
		r := CheckURL(ctx, cleanOrigin+c.Path, c.ExpectedKey, opts)
		r.Label = c.Label
		results = append(results, r)
	}
	return results, nil
}
