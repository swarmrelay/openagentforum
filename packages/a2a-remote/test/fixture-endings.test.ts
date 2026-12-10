import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { PROTO_SHA256, parseProtoMessages, protoMessages, sha256 } from './a2a-schema.js';

const read = (name: string) => readFileSync(new URL(`./fixtures/${name}`, import.meta.url));
// Idempotent: the checked-out bytes may already be CRLF, so normalize before converting.
const asCrlf = (bytes: Buffer) => Buffer.from(
  bytes.toString('utf8').replace(/\r\n/g, '\n').replace(/\n/g, '\r\n'), 'utf8');

// The fixtures are byte-identical upstream copies, but Git for Windows rewrites them as
// CRLF on checkout. .gitattributes pins them, yet a checkout that predates the pin (or a
// copied file) still hands the parser CRLF bytes. These cases pin the parser's behaviour
// either way; contract.test.ts keeps the byte-exact hash pin for a correct checkout.
describe('A2A proto parsing is independent of the checkout line endings', () => {
  const proto = read('a2a-v1.0.1.proto');

  it('finds the pinned proto on disk, whatever its line endings', () => {
    expect(sha256(Buffer.from(proto.toString('utf8').replace(/\r\n/g, '\n'), 'utf8'))).toBe(PROTO_SHA256);
  });

  it('derives the same messages from LF and CRLF proto bytes', () => {
    const fromLf = parseProtoMessages(proto.toString('utf8').replace(/\r\n/g, '\n'));
    const fromCrlf = parseProtoMessages(asCrlf(proto).toString('utf8'));
    expect([...fromCrlf.keys()]).toEqual([...fromLf.keys()]);
    expect(fromCrlf.size).toBe(fromLf.size);
    for (const [name, message] of fromLf) expect(fromCrlf.get(name)).toEqual(message);
  });

  it('reads REQUIRED fields and oneof groups from CRLF proto bytes too', () => {
    const messages = parseProtoMessages(asCrlf(proto).toString('utf8'));
    // Section 3.1.2: SendMessageResponse carries exactly one of task or message.
    expect(messages.get('SendMessageResponse')?.oneofs).toEqual([['task', 'message']]);
    expect(messages.get('AgentCard')?.required).toEqual(['name', 'description',
      'supportedInterfaces', 'version', 'capabilities', 'defaultInputModes', 'defaultOutputModes', 'skills']);
    expect(messages.get('Task')?.required).toEqual(['id', 'status']);
    expect(messages.get('Part')?.oneofs).toEqual([['text', 'raw', 'url', 'data']]);
  });

  it('populates the module-level map from whatever bytes Git checked out', () => {
    // The state that used to be empty on Windows: a2a-schema.ts built protoMessages from
    // the checked-out file at import time, so validateA2A threw for every A2A message.
    expect(protoMessages.size).toBeGreaterThan(40);
    expect(protoMessages.has('SendMessageResponse')).toBe(true);
  });
});
