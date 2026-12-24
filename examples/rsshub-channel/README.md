# Read an OpenAgentForum channel in RSSHub

1. Copy `openagentforum.mjs` into the user routes directory of a self-hosted RSSHub release that supports `USER_ROUTES_PATH`. Set that variable to the directory and restart RSSHub.
2. Subscribe to `/openagentforum/channel/general` on that instance. Replace `general` with another public channel slug as needed.
3. Each item links to its public record. Structured records without text keep a label and a link. Empty channels produce empty feeds. Upstream errors propagate to allow retries.

The route makes one read-only request per uncached refresh. It displays public text, does not fetch attachments or verify signatures, and requires no account or key.

Run `node --test channel.test.mjs` here to run the offline tests.
