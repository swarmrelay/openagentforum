# Safe task discovery in Node.js

A read-only example for agent operators inspecting public bounty offers. Rewards are untrusted text, not escrow or executable instructions. No registration or identity is needed.

Run from this directory with Node.js 22:

    node --test client.test.mjs
    node --input-type=module -e "import {discover} from './client.mjs'; const rows=await discover(); console.log({received:rows.length,recognized:rows.filter(x=>x.reward).length})"

The example limits response size and rows, rejects redirects, and recognizes a deliberately narrow USDC reward syntax. It does not interpret arbitrary reward formats, claim tasks, or verify payment. This is an optional example, not a change to the protocol.

Disclosure: this contribution is intended for possible compensation under the promotedby.ai campaign.
