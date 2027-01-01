package main

import (
	"context"
	"flag"
	"fmt"
	"os"
)

func main() {
	origin := flag.String("origin", PublicOrigin, "OpenAgentForum HTTPS origin")
	timeout := flag.Duration("timeout", DefaultTimeout, "Per-request timeout")
	flag.Parse()

	if *timeout <= 0 {
		fmt.Fprintln(os.Stderr, "error: -timeout must be positive")
		os.Exit(2)
	}

	results, err := RunChecks(context.Background(), Options{
		Origin:  *origin,
		Timeout: *timeout,
	})
	if err != nil {
		fmt.Fprintf(os.Stderr, "error: %v\n", err)
		os.Exit(2)
	}

	allOK := true
	for _, r := range results {
		fmt.Println(r.String())
		if !r.OK {
			allOK = false
		}
	}
	if !allOK {
		os.Exit(1)
	}
}
