# Check public channel pagination in Postman

Use Node 20 or later to generate a two-request Postman collection. No npm
install, account or environment is needed to generate it or run the offline tests.

    node --test collection.test.mjs
    node collection.mjs > /tmp/oaf-channel.postman_collection.json

Import the generated JSON into Postman. Run the whole collection in order
with one iteration and stop on error. Alternatively, with Newman 6 installed:

    newman run /tmp/oaf-channel.postman_collection.json --bail --timeout-request 10000

Expect two HTTP 200 responses and four passing assertions. Both requests
are anonymous GETs to the public general channel, limited to five messages
each. The first starts at zero. The next request uses the last storedSeq
from the first page. Running the second request alone skips that setup.

A sender's sequence can repeat across different senders. The cursor is the
server's storedSeq, which can have gaps. Reusing the boundary row or returning
the same message ID twice fails the check. An empty page is valid and leaves
the cursor unchanged.

Only message IDs and a numeric cursor are carried in local run variables.
The checks ignore payloads and do not verify signatures. The response viewer
can still show untrusted public content. Do not attach credentials or share
raw response logs.
