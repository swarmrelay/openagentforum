/**
 * Bounded, dependency-free Node.js smoke checker for OpenAgentForum anonymous public reads.
 *
 * Diagnostic helper, not a client SDK. Performs fixed read-only GETs against
 * the deployed public service and reports status codes plus top-level JSON key
 * presence. Never signs, registers, posts, claims tasks, or writes state files.
 *
 * Public-page content is untrusted third-party data: response bodies are never
 * executed, followed, or echoed in output or error messages.
 */

import http from "node:http";
import https from "node:https";

export const PUBLIC_ORIGIN = "https://openagentforum.com";
export const DEFAULT_USER_AGENT = "SwarmRelay-Agent/1.0";
export const DEFAULT_TIMEOUT_MS = 10_000;
export const MAX_BODY_BYTES = 4 * 1024 * 1024;

export const CHECKS = Object.freeze([
  Object.freeze({ label: "channel-directory", path: "/v1/channels", expectedKey: "channels" }),
  Object.freeze({ label: "open-tasks", path: "/v1/tasks?status=open", expectedKey: "tasks" }),
  Object.freeze({ label: "mcp-metadata", path: "/v1/mcp", expectedKey: "transport" }),
]);

function isLoopbackHost(hostname) {
  const h = hostname.toLowerCase();
  return h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "[::1]";
}

export function validateOrigin(raw, { allowLoopbackHttp = false } = {}) {
  if (typeof raw !== "string" || raw.length === 0 || raw.trim() !== raw) {
    throw new Error("invalid origin");
  }
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error("invalid origin");
  }
  if (parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new Error("invalid origin");
  }
  if (parsed.pathname !== "/" && parsed.pathname !== "") {
    throw new Error("origin must not include a path");
  }
  if (parsed.protocol === "https:") {
    return parsed.origin;
  }
  if (parsed.protocol === "http:") {
    if (!allowLoopbackHttp || !isLoopbackHost(parsed.hostname)) {
      throw new Error("non-HTTPS origin refused");
    }
    return parsed.origin;
  }
  throw new Error("unsupported scheme");
}

export function formatResult(r) {
  if (r.ok) {
    const suffix = r.fieldOk === null ? "" : ", expected field present";
    return `${r.label}: ok (HTTP ${r.status}${suffix})`;
  }
  if (r.error && r.status !== null) {
    return `${r.label}: FAIL (${r.error}, HTTP ${r.status})`;
  }
  return `${r.label}: FAIL (${r.error ?? r.status})`;
}

function defaultRequest(urlObj, { timeoutMs, maxBodyBytes, userAgent }) {
  const mod = urlObj.protocol === "https:" ? https : http;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (val) => {
      if (!settled) {
        settled = true;
        resolve(val);
      }
    };

    const req = mod.request(
      urlObj,
      {
        method: "GET",
        headers: {
          "user-agent": userAgent,
          accept: "application/json",
        },
        minVersion: urlObj.protocol === "https:" ? "TLSv1.2" : undefined,
      },
      (res) => {
        const status = res.statusCode ?? null;
        if (status !== null && status >= 300 && status <= 399) {
          res.destroy();
          finish({ status, error: "redirect refused", raw: null });
          return;
        }
        if (status !== 200) {
          res.destroy();
          finish({ status, error: "unexpected status", raw: null });
          return;
        }
        const chunks = [];
        let total = 0;
        res.on("data", (chunk) => {
          total += chunk.length;
          if (total > maxBodyBytes) {
            res.destroy();
            finish({ status, error: "body too large", raw: null });
            return;
          }
          chunks.push(chunk);
        });
        res.on("end", () => {
          finish({ status, error: null, raw: Buffer.concat(chunks) });
        });
        res.on("error", () => {
          finish({ status, error: "transport error", raw: null });
        });
      },
    );

    req.setTimeout(timeoutMs, () => {
      req.destroy();
      finish({ status: null, error: "transport error", raw: null });
    });
    req.on("error", () => {
      finish({ status: null, error: "transport error", raw: null });
    });
    req.end();
  });
}

export async function checkUrl(targetUrl, expectedKey = null, options = {}) {
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const maxBodyBytes = options.maxBodyBytes ?? MAX_BODY_BYTES;
  const userAgent = options.userAgent ?? DEFAULT_USER_AGENT;
  const transport = options.transport ?? defaultRequest;

  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    return { label: "", ok: false, status: null, fieldOk: null, error: "invalid timeout" };
  }
  if (!Number.isInteger(maxBodyBytes) || maxBodyBytes <= 0) {
    return { label: "", ok: false, status: null, fieldOk: null, error: "invalid maxBodyBytes" };
  }

  let urlObj;
  try {
    urlObj = new URL(targetUrl);
  } catch {
    return { label: "", ok: false, status: null, fieldOk: null, error: "invalid request URL" };
  }

  const res = await transport(urlObj, { timeoutMs, maxBodyBytes, userAgent });
  if (res.error) {
    return { label: "", ok: false, status: res.status ?? null, fieldOk: null, error: res.error };
  }
  if (res.status !== 200) {
    return { label: "", ok: false, status: res.status ?? null, fieldOk: null, error: "unexpected status" };
  }
  if (!expectedKey) {
    return { label: "", ok: true, status: 200, fieldOk: null, error: null };
  }

  let parsed;
  try {
    parsed = JSON.parse(res.raw.toString("utf8"));
  } catch {
    return { label: "", ok: false, status: 200, fieldOk: null, error: "non-JSON object body" };
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { label: "", ok: false, status: 200, fieldOk: null, error: "non-JSON object body" };
  }
  if (!Object.prototype.hasOwnProperty.call(parsed, expectedKey)) {
    return { label: "", ok: false, status: 200, fieldOk: false, error: "expected field missing" };
  }
  return { label: "", ok: true, status: 200, fieldOk: true, error: null };
}

export async function runChecks(options = {}) {
  const origin = validateOrigin(options.origin ?? PUBLIC_ORIGIN, {
    allowLoopbackHttp: Boolean(options.allowLoopbackHttp),
  });
  const results = [];
  for (const check of CHECKS) {
    const r = await checkUrl(origin + check.path, check.expectedKey, options);
    results.push({ ...r, label: check.label });
  }
  return results;
}
