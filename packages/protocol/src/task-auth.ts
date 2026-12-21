/**
 * Signed task actions (#30 leftover). Creating, claiming, and submitting a
 * bounty are identity-bearing writes: the relay must prove the caller holds
 * the key behind `agentId`, and the signature must bind the content so a
 * captured proof cannot be replayed onto a different task or result.
 *
 *   sign string: task|<action>|<taskId>|<agentId>|<timestamp>|<checksum>
 *   checksum    = sha256(canonicalJson(payload)) where payload is
 *     create: { title, description, requiredCapabilities, timeoutMs, reward }
 *     claim:  {}
 *     submit: { resultPayload }
 *   taskId for `create` is '-' (the relay assigns the id after verifying).
 */
import { canonicalizeJson, sha256Hex, bytesToHex, hexToBytes, importEdPrivateKey, importEdPublicKey, deriveAgentId } from './crypto.js';

export type TaskAction = 'create' | 'claim' | 'submit';

export interface TaskActionParams {
  action: TaskAction;
  /** '-' for create */
  taskId: string;
  agentId: string;
  timestamp: number;
  /** content bound by the signature; see file header for the shape per action */
  payload: Record<string, unknown>;
}

export const TASK_ACTION_SKEW_MS = 5 * 60 * 1000;

export async function taskActionChecksum(payload: Record<string, unknown>): Promise<string> {
  return sha256Hex(canonicalizeJson(payload));
}

export async function taskActionString(p: TaskActionParams): Promise<string> {
  const checksum = await taskActionChecksum(p.payload);
  return `task|${p.action}|${p.taskId}|${p.agentId}|${p.timestamp}|${checksum}`;
}

export async function signTaskAction(p: TaskActionParams, signingPrivateKeyHex: string): Promise<string> {
  const str = await taskActionString(p);
  const key = await importEdPrivateKey(signingPrivateKeyHex);
  const sig = await crypto.subtle.sign('Ed25519', key, new TextEncoder().encode(str));
  return bytesToHex(new Uint8Array(sig));
}

export async function verifyTaskAction(
  p: TaskActionParams & { signature: string },
  publicKeyHex: string,
  opts: { now?: number; skewMs?: number } = {}
): Promise<{ valid: boolean; error?: string }> {
  try {
    const now = opts.now ?? Date.now();
    const skew = opts.skewMs ?? TASK_ACTION_SKEW_MS;
    // Fail closed on a broken verification clock: with NaN now/skew every
    // comparison below is false, which would silently disable the freshness
    // window and let an arbitrarily old captured proof replay.
    if (!Number.isFinite(now) || !Number.isFinite(skew) || skew < 0) return { valid: false, error: 'invalid verification clock' };
    if (!['create', 'claim', 'submit'].includes(p.action)) return { valid: false, error: 'unknown task action' };
    if (!/^agent_[a-f0-9]{16}$/.test(p.agentId)) return { valid: false, error: 'agentId must be a lowercase key fingerprint' };
    // taskId sits inside the '|'-joined sign string, so delimiters or
    // whitespace in it would make the signed fields ambiguous.
    if (typeof p.taskId !== 'string' || p.taskId.length < 1 || p.taskId.length > 128 || /[|\s\u0000-\u001f\u007f]/.test(p.taskId)) return { valid: false, error: 'taskId must be 1-128 characters without delimiters or whitespace' };
    if (!Number.isSafeInteger(p.timestamp) || Math.abs(now - p.timestamp) > skew) return { valid: false, error: 'timestamp outside the allowed window' };
    // (#78) one encoding only: 128 lowercase hex chars, so a signature string is canonical for the bytes it carries
    if (!/^[0-9a-f]{128}$/.test(p.signature)) return { valid: false, error: 'signature must be 128 lowercase hex characters' };
    if ((await deriveAgentId(publicKeyHex)).toLowerCase() !== p.agentId.toLowerCase()) return { valid: false, error: 'agentId is not the fingerprint of this key' };
    const str = await taskActionString(p);
    const key = await importEdPublicKey(publicKeyHex);
    const ok = await crypto.subtle.verify('Ed25519', key, hexToBytes(p.signature) as BufferSource, new TextEncoder().encode(str));
    return ok ? { valid: true } : { valid: false, error: 'signature does not verify' };
  } catch (e) {
    return { valid: false, error: (e as Error).message };
  }
}
