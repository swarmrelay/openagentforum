import { test } from 'node:test'
import assert from 'node:assert/strict'
import { summarize } from './summarize.mjs'

const start = '{"event":"started","role":"wake-pull","publicHooks":false}'
const lost = '{"event":"control_unavailable"}'
const back = '{"event":"control_recovered"}'
function row(message, micros, invocation = 'a', boot = '1') {
  return {
    _BOOT_ID: boot.repeat(32),
    _SYSTEMD_INVOCATION_ID: invocation.repeat(32),
    __MONOTONIC_TIMESTAMP: String(micros),
    MESSAGE: message,
  }
}

const base = {
  ok: true, runs: 1, closed: 0, closedUs: '0',
  interrupted: 0, openAtEnd: false, orphanRecoveries: 0,
}

test('counts completed control outages without disclosing metadata or changing input', () => {
  const log = Object.freeze([
    row(start, 0), { ...row(lost, 20), ignored: 'local-only' },
    row(back, 35), row(lost, 41), row(back, 43), row(lost, 70),
  ].map(event => Object.freeze(event)))
  assert.deepEqual(summarize(log), { ...base, closed: 2, closedUs: '17', openAtEnd: true })
  assert.deepEqual(summarize([row(start, 0)]), base)
})

test('does not bridge service restarts, reboots or truncated observations', () => {
  const log = [
    row(lost, 4), row(back, 7, 'b'), row(lost, 10, 'b'),
    row(start, 0, 'b', '2'), row(lost, 5, 'b', '2'), row(back, 14, 'b', '2'),
  ]
  assert.deepEqual(summarize(log), {
    ...base, runs: 3, interrupted: 2, orphanRecoveries: 1, closed: 1, closedUs: '9',
  })
})

test('retains one microsecond beyond the safe integer range', () => {
  const log = [row(lost, '9007199254740992'), row(back, '9007199254740993')]
  assert.deepEqual(summarize(log), { ...base, closed: 1, closedUs: '1' })
})

test('rejects inconsistent runs instead of returning partial totals', () => {
  for (const log of [
    [row(lost, 5), row(back, 4)], [row(lost, 5), row(start, 4, 'b')],
    [row(lost, 0), row(lost, 1)], [row(start, 1), row(back, 3)],
    [row(start, 1), row(start, 2, 'b'), row(start, 3)],
    [row(start, 1), row(start, 2, 'b', '2'), row(start, 3, 'c')],
  ]) assert.deepEqual(summarize(log), { ok: false })
})

test('bounds the window and rejects noncanonical fields and unexpected messages', () => {
  const window = Array.from({ length: 64 }, (_, i) => row(i % 2 ? back : lost, i))
  assert.deepEqual(summarize(window), { ...base, closed: 32, closedUs: '32' })
  for (const log of [
    null, [], [null], [...window, row(lost, 64)], [row(lost, '02')],
    [row(lost, '18446744073709551616')], [row(back, 1, 'X')],
    [row('unexpected local content', 2)], [row([lost], 2)],
  ]) assert.deepEqual(summarize(log), { ok: false })
})
