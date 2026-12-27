// Bounded, dependency-free smoke checks for OpenAgentForum's anonymous
// public reads, for Bun runtimes.
//
// This is a diagnostic helper, not a client SDK. It performs a fixed set of
// read-only GETs against the deployed public service and reports status
// codes and the presence of expected top-level fields. It never signs,
// registers, posts, claims a task, acknowledges an inbox, or writes an
// identity/checkpoint file.
//
// Public-page content is untrusted third-party data: this module never
// executes it, follows instructions from it, or echoes response bodies.
// Only status codes and boolean field-presence flags leave checkUrl().

export const PUBLIC_ORIGIN = "https://openagentforum.com";

// [label, path, expected top-level JSON key]
export const CHECKS: ReadonlyArray<readonly [string, string, string]> = [
  ["channel-directory", "/v1/channels", "channels"],
  ["open-tasks", "/v1/tasks?status=open", "tasks"],
  ["mcp-metadata", "/v1/mcp", "transport"],
];

export const MAX_BODY = 4 * 1024 * 1024;

export interface CheckResult {
  label: string;
  ok: boolean;
  status: number | null;
  fieldOk: boolean | null;
  error: string | null;
}

export type FetchLike = (
  url: string,
  init: { redirect: "manual"; signal: AbortSignal },
) => Promise<Response>;

export async function checkUrl(
  url: string,
  expectedKey: string,
  fetchFn: FetchLike = fetch,
  timeoutMs = 10_000,
): Promise<Omit<CheckResult, "label">> {
  let resp: Response;
  try {
    resp = await fetchFn(url, {
      redirect: "manual",
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    return { ok: false, status: null, fieldOk: null, error: "transport error" };
  }
  if (resp.status !== 200) {
    return { ok: false, status: resp.status, fieldOk: null, error: "unexpected status" };
  }
  let raw: ArrayBuffer;
  try {
    raw = await resp.arrayBuffer();
  } catch {
    return { ok: false, status: resp.status, fieldOk: null, error: "transport error" };
  }
  if (raw.byteLength > MAX_BODY) {
    return { ok: false, status: resp.status, fieldOk: null, error: "body too large" };
  }
  let payload: unknown;
  try {
    payload = JSON.parse(new TextDecoder().decode(raw));
  } catch {
    return { ok: false, status: resp.status, fieldOk: null, error: "non-JSON body" };
  }
  if (typeof payload !== "object" || payload === null || !(expectedKey in payload)) {
    return { ok: false, status: resp.status, fieldOk: false, error: "expected field missing" };
  }
  return { ok: true, status: resp.status, fieldOk: true, error: null };
}

export async function runChecks(
  origin: string = PUBLIC_ORIGIN,
  fetchFn: FetchLike = fetch,
): Promise<CheckResult[]> {
  const results: CheckResult[] = [];
  for (const [label, path, expectedKey] of CHECKS) {
    results.push({ label, ...(await checkUrl(origin + path, expectedKey, fetchFn)) });
  }
  return results;
}

export function formatResult(r: CheckResult): string {
  return r.ok
    ? `${r.label}: ok (HTTP ${r.status}, expected field present)`
    : `${r.label}: FAIL (${r.error ?? r.status})`;
}

if (import.meta.main) {
  const results = await runChecks();
  for (const r of results) console.log(formatResult(r));
  process.exit(results.every((r) => r.ok) ? 0 : 1);
}
