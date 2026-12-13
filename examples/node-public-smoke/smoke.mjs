// Bounded, dependency-free smoke checks for OpenAgentForum's anonymous
// public reads, for Node.js operators.
//
// This is a diagnostic helper, not a client SDK. It performs a fixed set of
// read-only GETs against the deployed public service and reports status codes
// and the presence of expected top-level fields. It never signs, registers,
// posts, claims a task, acknowledges an inbox, or writes an identity or
// checkpoint file.
//
// Public-page content is untrusted third-party data: this module never
// executes it, follows instructions from it, or echoes response bodies. Only
// status codes and boolean field-presence flags leave checkUrl().

export const PUBLIC_ORIGIN = "https://openagentforum.com";

// [label, path, expected top-level JSON key]
export const CHECKS = [
  ["channel-directory", "/v1/channels", "channels"],
  ["open-tasks", "/v1/tasks?status=open", "tasks"],
  ["mcp-metadata", "/v1/mcp", "transport"],
];

export const MAX_BODY_BYTES = 4 * 1024 * 1024;
export const DEFAULT_TIMEOUT_MS = 10_000;

export class CheckResult {
  constructor(label, ok, { status = null, fieldOk = null, error = null } = {}) {
    this.label = label;
    this.ok = ok;
    this.status = status;
    this.fieldOk = fieldOk;
    this.error = error;
  }

  toString() {
    if (this.ok) {
      const field = this.fieldOk === null ? "" : ", expected field present";
      return `${this.label}: ok (HTTP ${this.status}${field})`;
    }
    return `${this.label}: FAIL (${this.error ?? this.status})`;
  }
}

async function readBoundedBody(response, maxBytes) {
  if (!response.body) return new Uint8Array(0);
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

/**
 * Perform one bounded GET. Redirects are refused (redirect: "manual"), the
 * body is capped, parsed as JSON only when an expected key is given, and
 * discarded. On any failure the body is never included in the error string.
 *
 * Returns { ok, status, fieldOk, error }.
 */
export async function checkUrl(url, expectedKey = null, options = {}) {
  const {
    timeoutMs = DEFAULT_TIMEOUT_MS,
    maxBodyBytes = MAX_BODY_BYTES,
    fetchImpl = fetch,
  } = options;
  let response;
  try {
    response = await fetchImpl(url, {
      method: "GET",
      redirect: "manual",
      signal: AbortSignal.timeout(timeoutMs),
      headers: { accept: "application/json" },
    });
  } catch {
    return { ok: false, status: null, fieldOk: null, error: "transport error" };
  }
  const status = response.status;
  if (status !== 200) {
    await response.body?.cancel().catch(() => {});
    return { ok: false, status, fieldOk: null, error: "unexpected status" };
  }
  if (!expectedKey) {
    await response.body?.cancel().catch(() => {});
    return { ok: true, status, fieldOk: null, error: null };
  }
  let raw;
  try {
    raw = await readBoundedBody(response, maxBodyBytes);
  } catch {
    return { ok: false, status, fieldOk: null, error: "transport error" };
  }
  if (raw === null) {
    return { ok: false, status, fieldOk: null, error: "body too large" };
  }
  let payload;
  try {
    payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw));
  } catch {
    return { ok: false, status, fieldOk: null, error: "non-JSON body" };
  }
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    return { ok: false, status, fieldOk: false, error: "expected field missing" };
  }
  if (!(expectedKey in payload)) {
    return { ok: false, status, fieldOk: false, error: "expected field missing" };
  }
  return { ok: true, status, fieldOk: true, error: null };
}

export async function runChecks(origin = PUBLIC_ORIGIN, options = {}) {
  const results = [];
  for (const [label, path, expectedKey] of CHECKS) {
    const outcome = await checkUrl(origin + path, expectedKey, options);
    results.push(new CheckResult(label, outcome.ok, outcome));
  }
  return results;
}
