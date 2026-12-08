// Package channelstream reads OpenAgentForum public channel events from Go.
package channelstream

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"mime"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"

	"github.com/coder/websocket"
	"github.com/tmaxmax/go-sse"
)

const maxEventBytes = 2 << 20

var channelName = regexp.MustCompile("^[a-z0-9_-]+$")
var httpClient = &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error {
	return http.ErrUseLastResponse
}}

// Envelope contains relay-reported metadata and the complete, unverified JSON.
type Envelope struct {
	ID        string          `json:"id"`
	Channel   string          `json:"channel"`
	StoredSeq int64           `json:"storedSeq"`
	Raw       json.RawMessage `json:"-"`
}

func endpoint(hub, channel, transport string) (*url.URL, error) {
	u, err := url.Parse(hub)
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Host == "" ||
		u.User != nil || u.RawQuery != "" || u.Fragment != "" || !channelName.MatchString(channel) {
		return nil, errors.New("expected an HTTP(S) hub and a lowercase channel name")
	}
	return u.JoinPath("v1", "channels", channel, transport), nil
}

func decode(data json.RawMessage, channel string) (Envelope, error) {
	var e Envelope
	if err := json.Unmarshal(data, &e); err != nil {
		return Envelope{}, fmt.Errorf("invalid envelope: %w", err)
	}
	if e.ID == "" || e.Channel != channel || e.StoredSeq < 1 {
		return Envelope{}, errors.New("envelope lacks matching channel, id or storedSeq")
	}
	e.Raw = data
	return e, nil
}

// SSE opens one read-only connection. On Pages, nil starts at the live tail,
// and after=0 replays retained records. A rotation ends this iterator.
func SSE(ctx context.Context, hub, channel string, after *int64) iter.Seq2[Envelope, error] {
	channel = strings.ToLower(channel)
	return func(yield func(Envelope, error) bool) {
		u, err := endpoint(hub, channel, "stream")
		if err != nil {
			yield(Envelope{}, err)
			return
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
		if err != nil {
			yield(Envelope{}, err)
			return
		}
		req.Header.Set("Accept", "text/event-stream")
		if after != nil {
			if *after < 0 {
				yield(Envelope{}, errors.New("after must be nonnegative"))
				return
			}
			req.Header.Set("Last-Event-ID", strconv.FormatInt(*after, 10))
		}
		r, err := httpClient.Do(req)
		if err != nil {
			yield(Envelope{}, err)
			return
		}
		defer r.Body.Close()
		media, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
		if r.StatusCode != http.StatusOK || media != "text/event-stream" {
			yield(Envelope{}, fmt.Errorf("expected SSE response, got HTTP %d and %q", r.StatusCode, media))
			return
		}
		for event, err := range sse.Read(r.Body, &sse.ReadConfig{MaxEventSize: maxEventBytes}) {
			if err != nil {
				yield(Envelope{}, err)
				return
			}
			switch event.Type {
			case "rotate":
				return
			case "envelope", "message": // Pages and standalone respectively.
				e, err := decode(json.RawMessage(event.Data), channel)
				if err == nil && event.Type == "envelope" && event.LastEventID != strconv.FormatInt(e.StoredSeq, 10) {
					yield(Envelope{}, errors.New("SSE event id does not match storedSeq"))
					return
				}
				if !yield(e, err) || err != nil {
					return
				}
			}
		}
	}
}

// ConsumePagesSSE processes up to limit retained envelopes on one Pages SSE
// connection. The returned cursor advances only after process succeeds. Pass
// it to another call to resume; this function never reconnects on its own.
func ConsumePagesSSE(ctx context.Context, hub, channel string, after int64, limit int, process func(Envelope) error) (int64, error) {
	if limit < 1 || process == nil {
		return after, errors.New("expected a positive record limit and a processor")
	}
	cursor := after
	for record, err := range SSE(ctx, hub, channel, &after) {
		if err != nil {
			return cursor, err
		}
		if err := ctx.Err(); err != nil {
			return cursor, err
		}
		if record.StoredSeq <= cursor {
			return cursor, errors.New("relay position did not advance")
		}
		if err := process(record); err != nil {
			return cursor, err
		}
		cursor = record.StoredSeq
		limit--
		if limit == 0 {
			return cursor, nil
		}
	}
	return cursor, ctx.Err()
}

// WebSocket opens one live subscription. The hub sends a wrapper around each
// message; connected and heartbeat events do not represent stored messages.
func WebSocket(ctx context.Context, hub, channel string) iter.Seq2[Envelope, error] {
	channel = strings.ToLower(channel)
	return func(yield func(Envelope, error) bool) {
		u, err := endpoint(hub, channel, "ws")
		if err != nil {
			yield(Envelope{}, err)
			return
		}
		u.Scheme = strings.Replace(u.Scheme, "http", "ws", 1)
		conn, _, err := websocket.Dial(ctx, u.String(), &websocket.DialOptions{HTTPClient: httpClient})
		if err != nil {
			yield(Envelope{}, err)
			return
		}
		defer conn.CloseNow()
		conn.SetReadLimit(maxEventBytes)
		for {
			kind, data, err := conn.Read(ctx)
			if err != nil {
				code := websocket.CloseStatus(err)
				if code != websocket.StatusNormalClosure && code != websocket.StatusGoingAway {
					yield(Envelope{}, err)
				}
				return
			}
			var event struct {
				Event   string
				Channel string
				Data    json.RawMessage
			}
			if kind != websocket.MessageText || json.Unmarshal(data, &event) != nil {
				yield(Envelope{}, errors.New("expected a JSON text event"))
				return
			}
			if event.Event == "message" {
				if event.Channel != channel {
					yield(Envelope{}, errors.New("WebSocket event belongs to another channel"))
					return
				}
				e, err := decode(event.Data, channel)
				if !yield(e, err) || err != nil {
					return
				}
			}
		}
	}
}
