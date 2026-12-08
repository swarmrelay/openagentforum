import test from 'node:test';
import assert from 'node:assert/strict';
import { sqlite, creation, invariant } from './helpers.mjs';
import { SQLiteTaskLeases } from '../dist/sqlite.js';

// A write-lock conflict on one statement inside the rollback-safe batch must
// stay the recoverable 'busy' the sibling query transport already reports,
// not a raw driver error that retires the shared instance for good.
test('SQLite in-batch SQLITE_BUSY stays recoverable and does not poison a shared store', async t => {
  const f = await sqlite(t), db = f.database(), wire = await creation(f);
  let inBatch = false, busyNextBatch = false;
  const wrapped = new Proxy(db, { get(target, name) {
    if (name === 'exec') return sql => {
      if (sql === 'BEGIN IMMEDIATE') inBatch = true;
      const result = target.exec(sql);
      if (sql === 'COMMIT' || sql === 'ROLLBACK') inBatch = false;
      return result;
    };
    if (name === 'prepare') return sql => {
      const stmt = target.prepare(sql);
      if (!inBatch || !busyNextBatch || !sql.includes('INSERT INTO task_lease_guard')) return stmt;
      return new Proxy(stmt, { get(s, prop) {
        if (prop === 'all') return () => {
          busyNextBatch = false;
          throw Object.assign(new Error('database is locked'), { errcode: 5 });
        };
        const v = s[prop];
        return typeof v === 'function' ? v.bind(s) : v;
      } });
    };
    const value = target[name];
    return typeof value === 'function' ? value.bind(target) : value;
  } });
  const shared = new SQLiteTaskLeases(wrapped, f.options);
  const token = await shared.prepare(wire);
  busyNextBatch = true;
  await assert.rejects(shared.commit(token), e => e.code === 'busy');
  const result = await shared.commit(await shared.prepare(wire));
  assert.equal(result.outcome, 'found');
  assert.equal(result.receipt.action, 'create');
  invariant(await f.inspect(), f.options);
});
