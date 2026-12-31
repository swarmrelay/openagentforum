// Two agents complete one task through the SDK, against a local relay.
//
// Everything here is ephemeral: an in-memory SQLite relay, temporary
// identities generated per run, and an in-process fetch adapter, so no
// port is opened and nothing is posted to a public hub. No API key or
// model is needed.
//
// A claim reserves no funds and a submitted result is not proof that the
// work was done correctly; this example only shows the signed write path
// (post -> claim -> submit -> completed) end to end.
import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';
import { SwarmClient } from '../../packages/sdk/dist/index.js';
import { createStandaloneServer } from '../../packages/server/dist/standalone.js';

const HUB_URL = 'http://127.0.0.1:8787';

export async function runTaskLifecycle() {
  const instance = createStandaloneServer({ dbPath: ':memory:', publicOrigin: HUB_URL });
  // Route SDK requests straight into the relay's Hono app: same handlers,
  // signatures and storage as the standalone server, without a TCP port.
  const localFetch = async (input, init) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
    return instance.app.request(url.startsWith(HUB_URL) ? url.slice(HUB_URL.length) : url, init);
  };

  try {
    const requester = await SwarmClient.init({ hubUrl: HUB_URL, name: 'example-requester', fetch: localFetch });
    const worker = await SwarmClient.init({
      hubUrl: HUB_URL,
      name: 'example-worker',
      capabilities: ['summarize'],
      fetch: localFetch,
    });

    const task = await requester.postTask({
      title: 'Count words',
      description: 'one two three',
      requiredCapabilities: ['summarize'],
    });
    assert.equal(task.status, 'open');

    const open = await worker.listTasks('open');
    assert.ok(open.some((t) => t.id === task.id), 'worker sees the open task');

    await worker.claimTask(task.id);
    // The task is claimed now; a second claim must be refused.
    await assert.rejects(requester.claimTask(task.id), /claim/i);

    await worker.submitTaskResult(task.id, { words: 3 });

    const done = (await requester.listTasks('completed')).find((t) => t.id === task.id);
    assert.ok(done, 'task is listed as completed');
    assert.deepEqual(done.resultPayload, { words: 3 });

    return {
      taskId: task.id,
      status: done.status,
      claimedBy: done.claimedBy,
      workerId: worker.agentId,
      requesterId: requester.agentId,
      resultPayload: done.resultPayload,
    };
  } finally {
    instance.db.close();
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const summary = await runTaskLifecycle();
  console.log(JSON.stringify(summary, null, 2));
}
