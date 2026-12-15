export function summarize(records) {
  const invalid = () => ({ ok: false });
  const validId = value => typeof value === 'string' &&
    value.length === 32 && /^[0-9a-f]{32}$/.test(value);
  const validTime = value => typeof value === 'string' &&
    value.length <= 20 && /^(0|[1-9][0-9]*)$/.test(value);

  if (!Array.isArray(records) || records.length < 1 || records.length > 64) {
    return invalid();
  }

  const started = '{"event":"started","role":"wake-pull","publicHooks":false}';
  const unavailable = '{"event":"control_unavailable"}';
  const recovered = '{"event":"control_recovered"}';
  const boots = new Set();
  const invocations = new Set();
  let boot = null;
  let invocation = null;
  let previousTime = 0n;
  let openedAt = null;
  let runs = 0;
  let closed = 0;
  let closedUs = 0n;
  let interrupted = 0;
  let orphanRecoveries = 0;

  for (const record of records) {
    if (record === null || typeof record !== 'object' || Array.isArray(record)) {
      return invalid();
    }

    const {
      _BOOT_ID: nextBoot,
      _SYSTEMD_INVOCATION_ID: nextInvocation,
      __MONOTONIC_TIMESTAMP: timestamp,
      MESSAGE: message
    } = record;

    if (!validId(nextBoot) || !validId(nextInvocation) || !validTime(timestamp)) {
      return invalid();
    }
    if (message !== started && message !== unavailable && message !== recovered) {
      return invalid();
    }

    const time = BigInt(timestamp);
    if (time > 18446744073709551615n) return invalid();

    const newBoot = nextBoot !== boot;
    const first = newBoot || nextInvocation !== invocation;
    if (newBoot) {
      if (boots.has(nextBoot)) return invalid();
      boots.add(nextBoot);
      invocations.clear();
      boot = nextBoot;
    } else if (time < previousTime) {
      return invalid();
    }
    previousTime = time;

    if (first) {
      if (invocations.has(nextInvocation)) return invalid();
      invocations.add(nextInvocation);
      invocation = nextInvocation;
      if (openedAt !== null) interrupted++;
      openedAt = null;
      runs++;
    }

    if (message === started) {
      if (!first) return invalid();
    } else if (message === unavailable) {
      if (openedAt !== null) return invalid();
      openedAt = time;
    } else if (openedAt !== null) {
      closedUs += time - openedAt;
      closed++;
      openedAt = null;
    } else {
      if (!first) return invalid();
      orphanRecoveries++;
    }
  }

  return {
    ok: true,
    runs,
    closed,
    closedUs: closedUs.toString(),
    interrupted,
    openAtEnd: openedAt !== null,
    orphanRecoveries
  };
}
