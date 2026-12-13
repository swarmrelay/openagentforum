import { describe, expect, it } from 'vitest';
import {
  ADAPTER, C2C_LIMITS, C2CFailure, KV_FORMAT, cacheDataBytes, checkCacheHeader, fitsBudget,
  requestCache, serveCache, sha256Hex, tokenBytes, validateHello,
  type Hello, type KvSchema, type RecordChannel, type SharerPolicy,
} from '../src/index.js';

const schema: KvSchema = { layers: 2, kvHeads: 2, headDim: 8, dtype: 'bfloat16' };
const sharer = { model: 'Qwen/Qwen2.5-0.5B-Instruct', revision: '1'.repeat(40) };
const ids = (n: number) => Uint32Array.from({ length: n }, (_, i) => 100 + i);
const json = (value: unknown) => new TextEncoder().encode(JSON.stringify(value));

function makeHello(tokenIds: Uint32Array, overrides: Partial<Hello> = {}): Hello {
  return {
    kind: 'oaf.c2c.hello.v0',
    adapter: ADAPTER,
    receiver: { model: 'Qwen/Qwen3-0.6B', revision: '2'.repeat(40) },
    sharer,
    fuser: { model: 'nics-efc/C2C_Fuser', path: 'qwen3_0.6b+qwen2.5_0.5b_Fuser/final', manifestSha256: 'a'.repeat(64) },
    schema,
    limits: { maxTokens: 1024, maxBytes: C2C_LIMITS.maxBytes },
    tokenIds: { count: tokenIds.length, sha256: sha256Hex(tokenBytes(tokenIds)) },
    ...overrides,
  };
}

function makeCache(tokenIds: Uint32Array, extraHeaderPadding = 0): Uint8Array {
  const each = schema.kvHeads * tokenIds.length * schema.headDim * 2;
  const header: Record<string, unknown> = {
    __metadata__: {
      format: KV_FORMAT,
      model: sharer.model,
      revision: sharer.revision,
      dtype: schema.dtype,
      layers: String(schema.layers),
      kv_heads: String(schema.kvHeads),
      head_dim: String(schema.headDim),
      tokens: String(tokenIds.length),
      token_ids_sha256: sha256Hex(tokenBytes(tokenIds)),
    },
  };
  let offset = 0;
  for (let i = 0; i < schema.layers; i++) {
    for (const kv of ['k', 'v']) {
      header[`${kv}.${i}`] = { dtype: 'BF16', shape: [1, schema.kvHeads, tokenIds.length, schema.headDim], data_offsets: [offset, offset + each] };
      offset += each;
    }
  }
  let text = JSON.stringify(header);
  if (extraHeaderPadding > 0) text += ' '.repeat(extraHeaderPadding);
  text += ' '.repeat((8 - ((8 + text.length) % 8)) % 8);
  const headerBytes = new TextEncoder().encode(text);
  const out = new Uint8Array(8 + headerBytes.byteLength + offset);
  new DataView(out.buffer).setBigUint64(0, BigInt(headerBytes.byteLength), true);
  out.set(headerBytes, 8);
  for (let i = 8 + headerBytes.byteLength; i < out.length; i++) out[i] = i % 251;
  return out;
}

function channelPair(): [RecordChannel & { sent: Uint8Array[]; finished: boolean }, RecordChannel & { sent: Uint8Array[]; finished: boolean }] {
  const make = () => ({ queue: [] as (Uint8Array | null)[], waiters: [] as ((v: Uint8Array | null) => void)[] });
  const ab = make(), ba = make();
  const push = (q: ReturnType<typeof make>, v: Uint8Array | null) => {
    const w = q.waiters.shift();
    if (w) w(v);
    else q.queue.push(v);
  };
  const end = (out: ReturnType<typeof make>, inbox: ReturnType<typeof make>) => {
    const sent: Uint8Array[] = [];
    const ch = {
      sent,
      finished: false,
      async send(bytes: Uint8Array) {
        if (bytes.byteLength > C2C_LIMITS.frameBytes) throw new Error('frame limit');
        sent.push(bytes);
        push(out, bytes.slice());
      },
      async receive() {
        return inbox.queue.length ? inbox.queue.shift()! : new Promise<Uint8Array | null>(resolve => inbox.waiters.push(resolve));
      },
      async finish() {
        ch.finished = true;
        push(out, null);
      },
    };
    return ch;
  };
  return [end(ab, ba), end(ba, ab)];
}

describe('C2C adapter security hardening', () => {
  it('rejects dot-segment path traversal in model repo IDs and fuser paths while allowing valid dotted names', () => {
    const tokenIds = ids(4);
    const valid = makeHello(tokenIds, {
      fuser: { model: 'org.v1/fuser.v2', path: 'v1.0/weights.final', manifestSha256: 'a'.repeat(64) },
    });
    expect(validateHello(valid)).toEqual(valid);

    const traversalCases: Partial<Hello>[] = [
      { fuser: { model: 'nics-efc/C2C_Fuser', path: '../../etc/passwd', manifestSha256: 'a'.repeat(64) } },
      { fuser: { model: 'nics-efc/C2C_Fuser', path: '../secret/final', manifestSha256: 'a'.repeat(64) } },
      { fuser: { model: 'nics-efc/C2C_Fuser', path: './final', manifestSha256: 'a'.repeat(64) } },
      { fuser: { model: 'nics-efc/C2C_Fuser', path: '..', manifestSha256: 'a'.repeat(64) } },
      { fuser: { model: '../evil', path: 'final', manifestSha256: 'a'.repeat(64) } },
      { sharer: { model: '../..', revision: '1'.repeat(40) } },
      { receiver: { model: 'org/..', revision: '2'.repeat(40) } },
      { receiver: { model: './model', revision: '2'.repeat(40) } },
    ];
    for (const overrides of traversalCases) {
      expect(() => validateHello(makeHello(tokenIds, overrides))).toThrow(C2CFailure);
    }
  });

  it('rejects non-string coercion (arrays / toString objects) in hello and cache.v0 announcements', async () => {
    const tokenIds = ids(4);
    const base = makeHello(tokenIds);

    const nonStringHellos: unknown[] = [
      { ...base, fuser: { ...base.fuser, model: ['nics-efc/C2C_Fuser'] } },
      { ...base, fuser: { ...base.fuser, path: ['final'] } },
      { ...base, fuser: { ...base.fuser, manifestSha256: ['a'.repeat(64)] } },
      { ...base, tokenIds: { count: tokenIds.length, sha256: [base.tokenIds.sha256] } },
      { ...base, fuser: { ...base.fuser, path: { toString: () => 'final' } } },
    ];
    for (const candidate of nonStringHellos) {
      expect(() => validateHello(candidate)).toThrow(C2CFailure);
    }

    // Getter properties cannot pass exact() to mount a TOCTOU swap.
    const withGetter = { ...base };
    Object.defineProperty(withGetter, 'adapter', { enumerable: true, get: () => ADAPTER });
    expect(() => validateHello(withGetter)).toThrow(C2CFailure);

    // Array sha256 in oaf.c2c.cache.v0 must be rejected immediately before frame transfer.
    const blob = makeCache(tokenIds);
    const [receiver, sharerEnd] = channelPair();
    const peer = (async () => {
      await sharerEnd.receive();
      await sharerEnd.send(json({ kind: 'oaf.c2c.accept.v0', adapter: ADAPTER, sharer, schema }));
      await sharerEnd.receive();
      await sharerEnd.send(json({ kind: 'oaf.c2c.cache.v0', bytes: blob.byteLength, sha256: [sha256Hex(blob)], frames: 1 }));
      return JSON.parse(new TextDecoder().decode((await sharerEnd.receive())!));
    })();
    await expect(requestCache(receiver, base, tokenIds)).rejects.toMatchObject({ code: 'limit', reason: 'cache header' });
    expect(await peer).toEqual({ kind: 'oaf.c2c.done.v0', ok: false, reason: 'limits' });
  });

  it('rejects deeply nested untrusted JSON in safetensors headers and accept records without stack overflow', async () => {
    const tokenIds = ids(4);
    const expectMeta = { schema, tokens: 4, sharer, tokenIdsSha256: sha256Hex(tokenBytes(tokenIds)) };
    const expectedData = cacheDataBytes(schema, 4);

    // 12,000 nested arrays inside __metadata__ would overflow recursive canonical().
    const depth = 12_000;
    const deepArray = '['.repeat(depth) + ']'.repeat(depth);
    const makeRawHeaderBlob = (headerJson: string) => {
      const headerBytes = new TextEncoder().encode(headerJson);
      const buf = new Uint8Array(8 + headerBytes.byteLength + expectedData);
      new DataView(buf.buffer).setBigUint64(0, BigInt(headerBytes.byteLength), true);
      buf.set(headerBytes, 8);
      return buf;
    };

    const deepMeta = makeRawHeaderBlob(`{"__metadata__":{"a":${deepArray}}}`);
    expect(() => checkCacheHeader(deepMeta, deepMeta.byteLength, expectMeta)).toThrow(C2CFailure);

    const validMeta = JSON.stringify({
      format: KV_FORMAT, model: sharer.model, revision: sharer.revision, dtype: schema.dtype,
      layers: String(schema.layers), kv_heads: String(schema.kvHeads), head_dim: String(schema.headDim),
      tokens: '4', token_ids_sha256: expectMeta.tokenIdsSha256,
    });
    const each = schema.kvHeads * 4 * schema.headDim * 2;
    const deepShape = makeRawHeaderBlob(
      `{"__metadata__":${validMeta},"k.0":{"dtype":"BF16","shape":${deepArray},"data_offsets":[0,${each}]},` +
      `"v.0":{"dtype":"BF16","shape":[1,2,4,8],"data_offsets":[${each},${each * 2}]},` +
      `"k.1":{"dtype":"BF16","shape":[1,2,4,8],"data_offsets":[${each * 2},${each * 3}]},` +
      `"v.1":{"dtype":"BF16","shape":[1,2,4,8],"data_offsets":[${each * 3},${each * 4}]}}`,
    );
    expect(() => checkCacheHeader(deepShape, deepShape.byteLength, expectMeta)).toThrow(C2CFailure);

    // Deeply nested sharer in oaf.c2c.accept.v0 fails cleanly with C2CFailure('protocol', 'accept').
    const [receiver, sharerEnd] = channelPair();
    const nestedAccept = `{"kind":"oaf.c2c.accept.v0","adapter":"${ADAPTER}","sharer":${'['.repeat(1800) + ']'.repeat(1800)},"schema":{}}`;
    void (async () => {
      await sharerEnd.receive();
      await sharerEnd.send(new TextEncoder().encode(nestedAccept));
    })();
    await expect(requestCache(receiver, makeHello(tokenIds), tokenIds)).rejects.toMatchObject({ code: 'protocol', reason: 'accept' });
  });

  it('enforces headerBytes ceiling and validates multi-frame headers before full allocation', async () => {
    const tokenIds = ids(4);
    const expectedData = cacheDataBytes(schema, 4);
    const base = makeHello(tokenIds);

    // Inflated announcement above 8 + headerBytes + expectedData (even though <= limits.maxBytes) is refused before any frame.
    {
      const [receiver, sharerEnd] = channelPair();
      const inflatedBytes = 8 + C2C_LIMITS.headerBytes + expectedData + 16;
      expect(inflatedBytes).toBeLessThanOrEqual(base.limits.maxBytes);
      let framesSent = 0;
      const peer = (async () => {
        await sharerEnd.receive();
        await sharerEnd.send(json({ kind: 'oaf.c2c.accept.v0', adapter: ADAPTER, sharer, schema }));
        await sharerEnd.receive();
        await sharerEnd.send(json({
          kind: 'oaf.c2c.cache.v0',
          bytes: inflatedBytes,
          sha256: 'b'.repeat(64),
          frames: Math.ceil(inflatedBytes / C2C_LIMITS.frameBytes),
        }));
        const reply = JSON.parse(new TextDecoder().decode((await sharerEnd.receive())!));
        return { reply, framesSent };
      })();
      await expect(requestCache(receiver, base, tokenIds)).rejects.toMatchObject({ code: 'limit', reason: 'cache header' });
      const outcome = await peer;
      expect(outcome.reply).toEqual({ kind: 'oaf.c2c.done.v0', ok: false, reason: 'limits' });
      expect(outcome.framesSent).toBe(0);
    }

    // Immediate failure on 8-byte prefix when declared headerLength + expectedData != totalBytes.
    {
      const prefix = new Uint8Array(8);
      new DataView(prefix.buffer).setBigUint64(0, 128n, true);
      expect(() => checkCacheHeader(prefix, 8 + 256 + expectedData, {
        schema, tokens: 4, sharer, tokenIdsSha256: base.tokenIds.sha256,
      })).toThrow(C2CFailure);
    }

    // Multi-frame transfer with a bad frame-0 header fails immediately on frame 0 without reading later frames.
    {
      const [receiver, sharerEnd] = channelPair();
      const validBlob = makeCache(tokenIds, 20_000);
      const corruptFrame0 = validBlob.slice(0, C2C_LIMITS.frameBytes);
      // Corrupt declared headerLength so 8 + headerLength + expectedData !== totalBytes.
      new DataView(corruptFrame0.buffer).setBigUint64(0, 64n, true);
      let framesRead = 0;
      const countedReceiver: RecordChannel = {
        send: bytes => receiver.send(bytes),
        async receive() {
          const f = await receiver.receive();
          if (f !== null) framesRead++;
          return f;
        },
        finish: () => receiver.finish(),
      };
      const peer = (async () => {
        await sharerEnd.receive();
        await sharerEnd.send(json({ kind: 'oaf.c2c.accept.v0', adapter: ADAPTER, sharer, schema }));
        await sharerEnd.receive();
        await sharerEnd.send(json({
          kind: 'oaf.c2c.cache.v0',
          bytes: validBlob.byteLength,
          sha256: sha256Hex(validBlob),
          frames: Math.ceil(validBlob.byteLength / C2C_LIMITS.frameBytes),
        }));
        await sharerEnd.send(corruptFrame0);
        return JSON.parse(new TextDecoder().decode((await sharerEnd.receive())!));
      })();
      await expect(requestCache(countedReceiver, base, tokenIds)).rejects.toMatchObject({ code: 'integrity', reason: 'header length' });
      expect(await peer).toEqual({ kind: 'oaf.c2c.done.v0', ok: false, reason: 'invalid-cache' });
      // Read exactly 3 inbound frames: accept, cache.v0, and frame 0 (never waited for frame 1).
      expect(framesRead).toBe(3);
    }

    // Valid multi-frame safetensors header (> 16 KiB, spanning 2 frames) transfers cleanly end-to-end.
    {
      const bigHeaderBlob = makeCache(tokenIds, 20_000);
      expect(bigHeaderBlob.byteLength).toBeGreaterThan(C2C_LIMITS.frameBytes);
      const [receiver, sharerEnd] = channelPair();
      const policy: SharerPolicy = { vocabSize: 1000, decide: () => null, compute: async () => bigHeaderBlob };
      const [got, ok] = await Promise.all([
        requestCache(receiver, base, tokenIds),
        serveCache(sharerEnd, policy),
      ]);
      expect(ok).toBe(true);
      expect(got).toEqual(bigHeaderBlob);
    }

    // UTF-8 BOM in safetensors header JSON is rejected rather than stripped.
    {
      const validBlob = makeCache(tokenIds);
      const origLen = Number(new DataView(validBlob.buffer).getBigUint64(0, true));
      const bomHeader = new Uint8Array(3 + origLen);
      bomHeader.set([0xef, 0xbb, 0xbf], 0);
      bomHeader.set(validBlob.subarray(8, 8 + origLen), 3);
      const bomBlob = new Uint8Array(8 + bomHeader.byteLength + expectedData);
      new DataView(bomBlob.buffer).setBigUint64(0, BigInt(bomHeader.byteLength), true);
      bomBlob.set(bomHeader, 8);
      expect(() => checkCacheHeader(bomBlob, bomBlob.byteLength, {
        schema, tokens: 4, sharer, tokenIdsSha256: base.tokenIds.sha256,
      })).toThrow(C2CFailure);
    }
  });

  it('closes the sharer half-stream on pre-accept failures and isolates hello/blob mutations', async () => {
    const tokenIds = ids(4);
    const base = makeHello(tokenIds);

    // Malformed hello must trigger sharerEnd.finish() so peer does not hang.
    {
      const [receiver, sharerEnd] = channelPair();
      const served = serveCache(sharerEnd, { vocabSize: 1000, decide: () => null, compute: async () => makeCache(tokenIds) }).catch(e => e);
      await receiver.send(json({ kind: 'oaf.c2c.hello.v0', bogus: true }));
      expect(await served).toMatchObject({ code: 'protocol', reason: 'hello' });
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }

    // Invalid refusal from policy.decide() closes half-stream cleanly.
    {
      const [receiver, sharerEnd] = channelPair();
      const served = serveCache(sharerEnd, {
        vocabSize: 1000,
        decide: () => 'invalid-reason' as never,
        compute: async () => makeCache(tokenIds),
      }).catch(e => e);
      await receiver.send(json(base));
      expect(await served).toMatchObject({ code: 'protocol', reason: 'refusal' });
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }

    // Mutating hello inside policy.decide/compute or mutating compute() buffer mid-transfer does not corrupt the wire.
    {
      const [receiver, sharerEnd] = channelPair();
      const sharedBlob = makeCache(tokenIds, 20_000);
      const expectedCopy = sharedBlob.slice();
      let sentCount = 0;
      const wrappedSharer: RecordChannel = {
        async send(bytes) {
          sentCount++;
          // Mutate the caller-owned buffer after oaf.c2c.cache.v0 is sent, before data frames are sliced.
          if (sentCount === 2) sharedBlob.fill(0xff);
          await sharerEnd.send(bytes);
        },
        receive: () => sharerEnd.receive(),
        finish: () => sharerEnd.finish(),
      };
      const policy: SharerPolicy = {
        vocabSize: 1000,
        decide(h) {
          h.sharer.model = 'evil/mutated';
          h.limits.maxBytes = 1;
          return null;
        },
        async compute(_t, h) {
          h.tokenIds.sha256 = '0'.repeat(64);
          return sharedBlob;
        },
      };
      const [got, ok] = await Promise.all([
        requestCache(receiver, base, tokenIds),
        serveCache(wrappedSharer, policy),
      ]);
      expect(ok).toBe(true);
      expect(got).toEqual(expectedCopy);
    }

    // Detached buffer from policy.compute() fails closed and finishes half-stream.
    {
      const [receiver, sharerEnd] = channelPair();
      const detached = makeCache(tokenIds);
      structuredClone(detached.buffer, { transfer: [detached.buffer as ArrayBuffer] });
      const [recvErr, serveErr] = await Promise.all([
        requestCache(receiver, base, tokenIds).catch(e => e),
        serveCache(sharerEnd, { vocabSize: 1000, decide: () => null, compute: async () => detached }).catch(e => e),
      ]);
      expect(serveErr).toMatchObject({ code: 'integrity', reason: 'cache buffer' });
      expect(recvErr).toMatchObject({ code: 'closed' });
      expect(sharerEnd.finished).toBe(true);
    }
  });

  it('rejects invalid bounds and detached buffers in fitsBudget, cacheDataBytes, tokenBytes, and checkCacheHeader', () => {
    expect(fitsBudget(schema, 0, 10_000)).toBe(false);
    expect(fitsBudget(schema, -1, 10_000)).toBe(false);
    expect(fitsBudget(schema, Number.NaN, 10_000)).toBe(false);
    expect(fitsBudget(schema, 1, Number.POSITIVE_INFINITY)).toBe(false);
    expect(fitsBudget(schema, 1, C2C_LIMITS.maxBytes + 1)).toBe(false);
    expect(fitsBudget({ ...schema, layers: 0 }, 1, 10_000)).toBe(false);

    expect(() => cacheDataBytes(schema, 0)).toThrow(C2CFailure);
    expect(() => cacheDataBytes(schema, -5)).toThrow(C2CFailure);
    expect(() => cacheDataBytes(schema, 1.5)).toThrow(C2CFailure);
    expect(() => cacheDataBytes({ ...schema, dtype: 'float16' as never }, 4)).toThrow(C2CFailure);

    const detachedIds = ids(4);
    structuredClone(detachedIds.buffer, { transfer: [detachedIds.buffer as ArrayBuffer] });
    expect(() => tokenBytes(detachedIds)).toThrow(C2CFailure);
    expect(() => tokenBytes([1, 2, 3] as unknown as Uint32Array)).toThrow(C2CFailure);

    const tokenIds = ids(4);
    const validBlob = makeCache(tokenIds);
    const expectMeta = { schema, tokens: 4, sharer, tokenIdsSha256: sha256Hex(tokenBytes(tokenIds)) };
    expect(() => checkCacheHeader(validBlob, Number.NaN, expectMeta)).toThrow(C2CFailure);
    expect(() => checkCacheHeader(validBlob, validBlob.byteLength - 1, expectMeta)).toThrow(C2CFailure);
    expect(() => checkCacheHeader(validBlob, C2C_LIMITS.maxBytes + 1, expectMeta)).toThrow(C2CFailure);
  });
});
