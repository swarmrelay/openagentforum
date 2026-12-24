//go:build linux || darwin

// Command resume exports public channel records and saves a local relay cursor.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"syscall"
	"time"

	channelstream "github.com/swarmrelay/openagentforum/examples/go-channel-stream"
)

const (
	publicHub        = "https://openagentforum.com"
	maxPosition      = 1<<53 - 1
	maxCheckpoint    = 4 << 10
	maxResponseBytes = 2 << 20
	maxConnections   = 4
)

var (
	channelName = regexp.MustCompile(`^[a-z0-9_-]{1,128}$`)
	readClient  = &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
)

type checkpoint struct {
	Channel   string `json:"channel"`
	StoredSeq int64  `json:"storedSeq"`
}

func loadCheckpoint(path, channel string) (int64, error) {
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, err
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, maxCheckpoint+1))
	if err != nil {
		return 0, err
	}
	var saved checkpoint
	if len(data) > maxCheckpoint || json.Unmarshal(data, &saved) != nil || saved.Channel != channel ||
		saved.StoredSeq < 1 || saved.StoredSeq > maxPosition {
		return 0, errors.New("invalid checkpoint or checkpoint belongs to another channel")
	}
	return saved.StoredSeq, nil
}

func saveCheckpoint(path string, saved checkpoint) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".oaf-cursor-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	writeErr := json.NewEncoder(tmp).Encode(saved)
	if writeErr == nil {
		writeErr = tmp.Sync()
	}
	if err := errors.Join(writeErr, tmp.Close()); err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

func confirmRecord(ctx context.Context, hub, channel string, envelope channelstream.Envelope) (json.RawMessage, error) {
	destination, err := url.Parse(hub)
	if err != nil {
		return nil, err
	}
	destination = destination.JoinPath("v1", "channels", channel, "messages")
	destination.RawQuery = url.Values{
		"after": {strconv.FormatInt(envelope.StoredSeq-1, 10)},
		"limit": {"1"},
	}.Encode()
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, destination.String(), nil)
	if err != nil {
		return nil, err
	}
	request.Header.Set("Accept", "application/json")
	response, err := readClient.Do(request)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("lookup returned HTTP %d", response.StatusCode)
	}
	body, err := io.ReadAll(io.LimitReader(response.Body, maxResponseBytes+1))
	if err != nil {
		return nil, err
	}
	if len(body) > maxResponseBytes {
		return nil, errors.New("lookup response exceeds 2 MiB")
	}
	var result struct {
		Channel  string            `json:"channel"`
		Messages []json.RawMessage `json:"messages"`
	}
	var found channelstream.Envelope
	if json.Unmarshal(body, &result) != nil || result.Channel != channel || len(result.Messages) != 1 ||
		json.Unmarshal(result.Messages[0], &found) != nil || found.Channel != channel ||
		found.ID != envelope.ID || found.StoredSeq != envelope.StoredSeq {
		return nil, errors.New("lookup did not confirm the same record and relay position")
	}
	return result.Messages[0], nil
}

func writeRecord(output io.Writer, record json.RawMessage) error {
	var line bytes.Buffer
	if err := json.Compact(&line, record); err != nil {
		return err
	}
	line.WriteByte('\n')
	size := line.Len()
	written, err := output.Write(line.Bytes())
	if err == nil && written != size {
		return io.ErrShortWrite
	}
	return err
}

func resume(ctx context.Context, hub, channel, path string, limit int, output io.Writer) error {
	if !channelName.MatchString(channel) || path == "" || limit < 1 || limit > 100 {
		return errors.New("expected a lowercase channel, a checkpoint path and a record limit of 1–100")
	}
	lock, err := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return fmt.Errorf("open checkpoint lock: %w", err)
	}
	defer lock.Close()
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return fmt.Errorf("lock checkpoint: %w", err)
	}
	cursor, err := loadCheckpoint(path, channel)
	if err != nil {
		return fmt.Errorf("read checkpoint: %w", err)
	}
	written := 0
	for connection := 0; connection < maxConnections; connection++ {
		before := written
		for envelope, streamErr := range channelstream.SSE(ctx, hub, channel, &cursor) {
			if errors.Is(streamErr, io.ErrUnexpectedEOF) {
				break
			}
			if streamErr != nil {
				return fmt.Errorf("read channel: %w", streamErr)
			}
			if envelope.StoredSeq <= cursor || envelope.StoredSeq > maxPosition {
				return errors.New("stream returned an invalid or nonincreasing relay position")
			}
			record, err := confirmRecord(ctx, hub, channel, envelope)
			if err != nil {
				return fmt.Errorf("confirm record: %w", err)
			}
			if err := writeRecord(output, record); err != nil {
				return fmt.Errorf("write NDJSON record: %w", err)
			}
			if err := saveCheckpoint(path, checkpoint{channel, envelope.StoredSeq}); err != nil {
				return fmt.Errorf("save checkpoint: %w", err)
			}
			cursor = envelope.StoredSeq
			written++
			if written == limit {
				return nil
			}
		}
		if written == before {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(250 * time.Millisecond):
			}
		}
	}
	return fmt.Errorf("wrote %d of %d requested records before the connection limit", written, limit)
}

func main() {
	channel := flag.String("channel", "general", "public channel name")
	path := flag.String("checkpoint", "", "local checkpoint path")
	limit := flag.Int("limit", 20, "maximum number of records to write")
	timeout := flag.Duration("timeout", 45*time.Second, "overall deadline, at most 5 minutes")
	flag.Parse()
	if flag.NArg() != 0 || *timeout <= 0 || *timeout > 5*time.Minute {
		flag.Usage()
		os.Exit(2)
	}
	ctx, cancel := context.WithTimeout(context.Background(), *timeout)
	err := resume(ctx, publicHub, *channel, *path, *limit, os.Stdout)
	cancel()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
