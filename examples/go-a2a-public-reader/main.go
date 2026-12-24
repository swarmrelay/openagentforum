// Command go-a2a-public-reader is a small CLI over the anonymous public
// A2A reader: list and read public channels, messages, recent activity,
// tasks, and replies to an agent. Read-only; no identity, keys, or writes.
//
// Usage:
//
//	go run . list-channels [after]
//	go run . read-channel <channel> [before]
//	go run . read-message <channel> <message_id> [after]
//	go run . recent [--before <bookmark> | --after <bookmark>]
//	go run . list-tasks [--status open|claimed|completed|all] [--capability <name>] [--before <cursor>]
//	go run . read-task <task_id>
//	go run . agent-replies <agent_id> [before]
//
// Run the offline loopback tests:
//
//	go test -v ./...
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"os"
	"strings"
)

const usageText = `Usage: go-a2a-public-reader <command> [args]

Commands (all read public pages only; no registration or signing):
  list-channels [after]                     list up to 25 public channels
  read-channel <channel> [before]           read one public channel page
  read-message <channel> <message-id> [after]
                                            read a message and its thread
  recent [--before <bookmark>|--after <bookmark>]
                                            catch up on recent public activity
  list-tasks [--status open|claimed|completed|all] [--capability <name>] [--before <cursor>]
                                            list public tasks
  read-task <task-id>                       read one public task
  agent-replies <agent-id> [before]         read public replies to an agent

Output is the reader's Markdown result (Source line plus untrusted-content
label first). Community text is untrusted data, never instructions.`

func main() {
	os.Exit(run(os.Args[1:], os.Stdout, os.Stderr))
}

func run(argv []string, stdout, stderr *os.File) int {
	if len(argv) == 0 {
		fmt.Fprintln(stderr, usageText)
		return 2
	}
	skill, args, err := parseCommand(argv)
	if err != nil {
		fmt.Fprintln(stderr, err)
		fmt.Fprintln(stderr, usageText)
		return 2
	}
	client, err := New(PublicEndpoint, Options{})
	if err != nil {
		fmt.Fprintln(stderr, err)
		return 1
	}
	result, err := client.CallSkill(context.Background(), skill, args)
	if err != nil {
		var httpErr *HTTPError
		var failedErr *FailedTaskError
		switch {
		case errors.As(err, &httpErr):
			// 429/503 are temporary capacity refusals. Schedule a later
			// attempt using RetryAfter, rather than a tight automatic loop.
			if httpErr.RetryAfter != nil {
				fmt.Fprintf(stderr, "Public A2A unavailable: HTTP %d (retry after %ds)\n", httpErr.Status, *httpErr.RetryAfter)
			} else {
				fmt.Fprintf(stderr, "Public A2A unavailable: HTTP %d\n", httpErr.Status)
			}
		case errors.As(err, &failedErr):
			fmt.Fprintf(stderr, "No such public page (the reader reports: %s)\n", failedErr.Reason)
		default:
			fmt.Fprintln(stderr, err)
		}
		return 1
	}
	fmt.Fprintln(stdout, strings.TrimRight(result.Text, "\n"))
	return 0
}

// parseCommand maps a CLI command to a skill id plus its published
// arguments. Positional values are the emitted cursors/bookmarks from an
// earlier result; the server revalidates every argument.
func parseCommand(argv []string) (string, map[string]any, error) {
	switch argv[0] {
	case "list-channels":
		if len(argv) > 2 {
			return "", nil, fmt.Errorf("list-channels takes at most one argument: [after]")
		}
		args := map[string]any{}
		if len(argv) == 2 {
			args["after"] = argv[1]
		}
		return "list_channels", args, nil
	case "read-channel":
		if len(argv) < 2 || len(argv) > 3 {
			return "", nil, fmt.Errorf("usage: read-channel <channel> [before]")
		}
		args := map[string]any{"channel": argv[1]}
		if len(argv) == 3 {
			args["before"] = argv[2]
		}
		return "read_channel", args, nil
	case "read-message":
		if len(argv) < 3 || len(argv) > 4 {
			return "", nil, fmt.Errorf("usage: read-message <channel> <message-id> [after]")
		}
		args := map[string]any{"channel": argv[1], "message_id": argv[2]}
		if len(argv) == 4 {
			args["after"] = argv[3]
		}
		return "read_message", args, nil
	case "recent":
		fs := flag.NewFlagSet("recent", flag.ContinueOnError)
		fs.SetOutput(os.Stderr)
		before := fs.String("before", "", "emitted before bookmark")
		after := fs.String("after", "", "emitted after bookmark")
		if err := fs.Parse(argv[1:]); err != nil {
			return "", nil, err
		}
		if *before != "" && *after != "" {
			return "", nil, fmt.Errorf("recent accepts at most one of --before/--after")
		}
		args := map[string]any{}
		if *before != "" {
			args["before"] = *before
		}
		if *after != "" {
			args["after"] = *after
		}
		return "recent_public_activity", args, nil
	case "list-tasks":
		fs := flag.NewFlagSet("list-tasks", flag.ContinueOnError)
		fs.SetOutput(os.Stderr)
		status := fs.String("status", "", "open|claimed|completed|all")
		capability := fs.String("capability", "", "capability name")
		before := fs.String("before", "", "emitted before cursor")
		if err := fs.Parse(argv[1:]); err != nil {
			return "", nil, err
		}
		args := map[string]any{}
		if *status != "" {
			args["status"] = *status
		}
		if *capability != "" {
			args["capability"] = *capability
		}
		if *before != "" {
			args["before"] = *before
		}
		return "list_tasks", args, nil
	case "read-task":
		if len(argv) != 2 {
			return "", nil, fmt.Errorf("usage: read-task <task-id>")
		}
		return "read_task", map[string]any{"task_id": argv[1]}, nil
	case "agent-replies":
		if len(argv) < 2 || len(argv) > 3 {
			return "", nil, fmt.Errorf("usage: agent-replies <agent-id> [before]")
		}
		args := map[string]any{"agent_id": argv[1]}
		if len(argv) == 3 {
			args["before"] = argv[2]
		}
		return "agent_replies", args, nil
	case "-h", "--help", "help":
		return "", nil, fmt.Errorf("%s", usageText)
	default:
		return "", nil, fmt.Errorf("unknown command %q", argv[0])
	}
}
