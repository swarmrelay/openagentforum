import { describe, expect, it } from 'vitest';
import {
  ADAPTER, C2C_LIMITS, C2CFailure, cacheDataBytes, checkCacheHeader, requestCache, serveCache,
  sha256Hex, tokenBytes, validateHello, type CacheExpectation, type Hello, type KvSchema, type RecordChannel,
} from '../src/index.js';

const schema: KvSchema = { layers: 2, kvHeads: 2, headDim: 4, dtype: 'bfloat16' };
const sharer = { model: 'Qwen/Qwen2.5-0.5B-Instruct', revision: '1'.repeat(40) };
const json = (value: unknown) => new TextEncoder().encode(JSON.stringify(value));

function makeTokenIds(n = 4): Uint32Array {
  return Uint32Array.from({ length: n }, (_, i) => i + 1);
}

function makeHello(tokenIds: Uint32Array, overrides: Record<string, unknown> = {}): Hello {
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
  } as Hello;
}

function channelPair(): [RecordChannel & { finished: boolean }, RecordChannel & { finished: boolean }] {
  const make = () => ({ queue: [] as (Uint8Array | null)[], waiters: [] as ((v: Uint8Array | null) => void)[] });
  const ab = make(), ba = make();
  const push = (q: ReturnType<typeof make>, v: Uint8Array | null) => {
    const w = q.waiters.shift();
    if (w) w(v); else q.queue.push(v);
  };
  const end = (out: ReturnType<typeof make>, inbox: ReturnType<typeof make>) => {
    const state = {
      finished: false,
      async send(bytes: Uint8Array) { push(out, bytes.slice()); },
      async receive() { return inbox.queue.length ? inbox.queue.shift()! : new Promise<Uint8Array | null>(resolve => inbox.waiters.push(resolve)); },
      async finish() { state.finished = true; push(out, null); },
    };
    return state;
  };
  return [end(ab, ba), end(ba, ab)];
}

describe('C2C adapter wire type-safety and path-traversal hardening', () => {
  it('rejects non-string wire values that previously passed via String(...) coercion', () => {
    const tids = makeTokenIds(4);
    const valid = makeHello(tids);
    const badHellos: unknown[] = [
      { ...valid, fuser: { ...valid.fuser, path: null } },
      { ...valid, fuser: { ...valid.fuser, path: 123 } },
      { ...valid, fuser: { ...valid.fuser, path: true } },
      { ...valid, fuser: { ...valid.fuser, path: ['fuser/final'] } },
      { ...valid, fuser: { ...valid.fuser, model: ['nics-efc/C2C_Fuser'] } },
      { ...valid, fuser: { ...valid.fuser, manifestSha256: ['a'.repeat(64)] } },
      { ...valid, tokenIds: { count: 4, sha256: [valid.tokenIds.sha256] } },
    ];
    for (const candidate of badHellos) {
      expect(() => validateHello(candidate)).toThrow(C2CFailure);
    }
  });

  it('rejects array-coerced cache header sha256 in exchange', async () => {
    const tids = makeTokenIds(4);
    const h = makeHello(tids);
    const [receiver, sharerEnd] = channelPair();
    const expected = cacheDataBytes(schema, tids.length);
    const total = 10 + expected;
    const peer = (async () => {
      await sharerEnd.receive();
      await sharerEnd.send(json({ kind: 'oaf.c2c.accept.v0', adapter: ADAPTER, sharer: h.sharer, schema: h.schema }));
      await sharerEnd.receive();
      await sharerEnd.send(json({ kind: 'oaf.c2c.cache.v0', bytes: total, sha256: ['b'.repeat(64)], frames: 1 }));
      return JSON.parse(new TextDecoder().decode((await sharerEnd.receive())!));
    })();
    await expect(requestCache(receiver, h, tids)).rejects.toMatchObject({ code: 'limit', reason: 'cache header' });
    expect(await peer).toEqual({ kind: 'oaf.c2c.done.v0', ok: false, reason: 'limits' });
  });

  it('rejects dot and dot-dot path-traversal segments in model repos and fuser paths', () => {
    const tids = makeTokenIds(4);
    const valid = makeHello(tids);
    const badRepos = ['../..', './.', 'org/..', '../model', 'org/.', './model'];
    for (const repo of badRepos) {
      expect(() => validateHello({ ...valid, receiver: { ...valid.receiver, model: repo } })).toThrow(C2CFailure);
      expect(() => validateHello({ ...valid, sharer: { ...valid.sharer, model: repo } })).toThrow(C2CFailure);
      expect(() => validateHello({ ...valid, fuser: { ...valid.fuser, model: repo } })).toThrow(C2CFailure);
    }
    const badPaths = ['.', '..', '../secret', 'foo/../bar', 'a/b/..', './final', 'a/./b'];
    for (const badPath of badPaths) {
      expect(() => validateHello({ ...valid, fuser: { ...valid.fuser, path: badPath } })).toThrow(C2CFailure);
    }
  });
});

describe('C2C adapter DoS, JSON depth, and early header bounds', () => {
  it('rejects deeply nested JSON in safetensors headers with C2CFailure instead of stack-overflow RangeError', () => {
    const tids = makeTokenIds(4);
    const expectMeta: CacheExpectation = {
      schema,
      tokens: tids.length,
      sharer,
      tokenIdsSha256: sha256Hex(tokenBytes(tids)),
    };
    const deepNest = '['.repeat(5000) + ']'.repeat(5000);
    const headerJson = `{"__metadata__":${deepNest}}`;
    const headerBytes = new TextEncoder().encode(headerJson);
    const expectedData = cacheDataBytes(schema, tids.length);
    const total = 8 + headerBytes.byteLength + expectedData;
    const blob = new Uint8Array(total);
    new DataView(blob.buffer).setBigUint64(0, BigInt(headerBytes.byteLength), true);
    blob.set(headerBytes, 8);

    let thrown: unknown;
    try {
      checkCacheHeader(blob, total, expectMeta);
    } catch (error) {
      thrown = error;
    }
    expect(thrown).toBeInstanceOf(C2CFailure);
    expect(thrown).toMatchObject({ code: 'integrity', reason: 'header json' });
  });

  it('rejects deeply nested control records cleanly without excessive JSON recursion', async () => {
    const [receiver, sharerEnd] = channelPair();
    const deepControl = new TextEncoder().encode('{"a":' + '['.repeat(100) + ']'.repeat(100) + '}');
    await receiver.send(deepControl);
    await expect(serveCache(sharerEnd, {
      vocabSize: 1000,
      decide: () => null,
      compute: async () => new Uint8Array(),
    })).rejects.toMatchObject({ code: 'protocol', reason: 'control record' });
  });

  it('rejects mismatched headerLength on the first 8 bytes before buffering the full header', () => {
    const tids = makeTokenIds(4);
    const expectMeta: CacheExpectation = {
      schema,
      tokens: tids.length,
      sharer,
      tokenIdsSha256: sha256Hex(tokenBytes(tids)),
    };
    const expectedData = cacheDataBytes(schema, tids.length);
    const declaredTotal = 8 + 200_000 + expectedData;
    // Only 8 bytes arrived, claiming headerLength = 100_000 (leaving 100_000 slack bytes)
    const prefix = new Uint8Array(8);
    new DataView(prefix.buffer).setBigUint64(0, 100_000n, true);
    expect(() => checkCacheHeader(prefix, declaredTotal, expectMeta)).toThrow(C2CFailure);
    try {
      checkCacheHeader(prefix, declaredTotal, expectMeta);
    } catch (error) {
      expect(error).toMatchObject({ code: 'integrity', reason: 'header length' });
    }
  });

  it('caps announced cache.bytes to 8 + headerBytes + expectedData before allocating receive buffer', async () => {
    const tids = makeTokenIds(4); // tiny expectedData (256 bytes)
    const h = makeHello(tids);
    const [receiver, sharerEnd] = channelPair();
    const expected = cacheDataBytes(schema, tids.length);
    const overInflatedBytes = 8 + C2C_LIMITS.headerBytes + expected + 1;
    expect(overInflatedBytes).toBeLessThan(h.limits.maxBytes);

    const peer = (async () => {
      await sharerEnd.receive();
      await sharerEnd.send(json({ kind: 'oaf.c2c.accept.v0', adapter: ADAPTER, sharer: h.sharer, schema: h.schema }));
      await sharerEnd.receive();
      await sharerEnd.send(json({
        kind: 'oaf.c2c.cache.v0',
        bytes: overInflatedBytes,
        sha256: 'c'.repeat(64),
        frames: Math.ceil(overInflatedBytes / C2C_LIMITS.frameBytes),
      }));
      return JSON.parse(new TextDecoder().decode((await sharerEnd.receive())!));
    })();

    await expect(requestCache(receiver, h, tids)).rejects.toMatchObject({ code: 'limit', reason: 'cache header' });
    expect(await peer).toEqual({ kind: 'oaf.c2c.done.v0', ok: false, reason: 'limits' });
  });

  it('validates direct checkCacheHeader arguments (expectation and totalBytes)', () => {
    const tids = makeTokenIds(4);
    const validExpect: CacheExpectation = {
      schema,
      tokens: 4,
      sharer,
      tokenIdsSha256: sha256Hex(tokenBytes(tids)),
    };
    const shortPrefix = new Uint8Array(4);
    expect(() => checkCacheHeader(shortPrefix, 5, validExpect)).toThrow(C2CFailure);
    expect(() => checkCacheHeader(shortPrefix, Number.NaN, validExpect)).toThrow(C2CFailure);
    expect(() => checkCacheHeader(shortPrefix, 100, { ...validExpect, tokens: 0 })).toThrow(C2CFailure);
    expect(() => checkCacheHeader(shortPrefix, 100, { ...validExpect, sharer: { model: '../bad', revision: sharer.revision } })).toThrow(C2CFailure);
  });
});

describe('C2C adapter sharer cleanup and runtime input guards', () => {
  it('closes the sharer outbound direction via finish() on invalid hello, oversized control frame, or policy failure', async () => {
    // 1. Invalid hello
    {
      const [receiver, sharerEnd] = channelPair();
      await receiver.send(json({ kind: 'oaf.c2c.hello.v0', bad: true }));
      await expect(serveCache(sharerEnd, {
        vocabSize: 1000,
        decide: () => null,
        compute: async () => new Uint8Array(),
      })).rejects.toMatchObject({ code: 'protocol', reason: 'hello' });
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }

    // 2. Policy decide throws
    {
      const tids = makeTokenIds(4);
      const [receiver, sharerEnd] = channelPair();
      await receiver.send(json(makeHello(tids)));
      await expect(serveCache(sharerEnd, {
        vocabSize: 1000,
        decide: () => { throw new Error('policy unavailable'); },
        compute: async () => new Uint8Array(),
      })).rejects.toThrow('policy unavailable');
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }

    // 3. Policy returns an invalid refusal reason
    {
      const tids = makeTokenIds(4);
      const [receiver, sharerEnd] = channelPair();
      await receiver.send(json(makeHello(tids)));
      await expect(serveCache(sharerEnd, {
        vocabSize: 1000,
        decide: () => 'custom-free-text' as never,
        compute: async () => new Uint8Array(),
      })).rejects.toMatchObject({ code: 'protocol', reason: 'refusal' });
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }

    // 4. Policy compute returns a non-Uint8Array value
    {
      const tids = makeTokenIds(4);
      const [receiver, sharerEnd] = channelPair();
      const served = serveCache(sharerEnd, {
        vocabSize: 1000,
        decide: () => null,
        compute: async () => 'not-bytes' as unknown as Uint8Array,
      }).catch(e => e);
      await receiver.send(json(makeHello(tids)));
      expect(JSON.parse(new TextDecoder().decode((await receiver.receive())!))).toMatchObject({ kind: 'oaf.c2c.accept.v0' });
      await receiver.send(tokenBytes(tids));
      expect(await served).toMatchObject({ code: 'integrity', reason: 'computed cache' });
      expect(sharerEnd.finished).toBe(true);
      expect(await receiver.receive()).toBeNull();
    }
  });

  it('rejects non-Uint32Array tokenIds passed to requestCache', async () => {
    const tids = makeTokenIds(4);
    const [receiver] = channelPair();
    await expect(requestCache(receiver, makeHello(tids), [1, 2, 3, 4] as unknown as Uint32Array))
      .rejects.toMatchObject({ code: 'protocol', reason: 'token ids' });
  });
});
