import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import * as http from 'node:http';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import {
  CSV_COLUMNS,
  escapeCsvCell,
  exportPublicTasksCsv,
  fetchPublicTasks,
  parseTaskPage,
  tasksToCsv,
  validateEndpoint,
} from './public_tasks_csv.ts';
import type { PublicTaskRow } from './public_tasks_csv.ts';

const CLI_PATH = fileURLToPath(new URL('./public_tasks_csv.ts', import.meta.url));
const EXAMPLE_DIR = fileURLToPath(new URL('.', import.meta.url));

interface TestServer {
  server: http.Server;
  baseUrl: string;
}

function startServer(handler: http.RequestListener): Promise<TestServer> {
  const { promise, resolve, reject } = Promise.withResolvers<TestServer>();
  const server = http.createServer(handler);
  server.on('error', reject);
  server.listen(0, '127.0.0.1', () => {
    const address = server.address();
    try {
      assert.ok(address && typeof address === 'object');
    } catch (error) {
      reject(error);
      return;
    }
    resolve({ server, baseUrl: `http://127.0.0.1:${address.port}` });
  });
  return promise;
}

async function stopServer(server: http.Server): Promise<void> {
  const { promise, resolve } = Promise.withResolvers<void>();
  server.closeAllConnections();
  server.close(() => resolve());
  return promise;
}

function jsonResponse(res: http.ServerResponse, status: number, payload: unknown): void {
  const body = Buffer.from(JSON.stringify(payload), 'utf8');
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': String(body.length),
  });
  res.end(body);
}

function runCliProcess(args: string[]): Promise<{ code: number; stdout: string; stderr: string }> {
  const { promise, resolve, reject } = Promise.withResolvers<{
    code: number;
    stdout: string;
    stderr: string;
  }>();
  execFile(
    process.execPath,
    ['--no-warnings', '--experimental-strip-types', CLI_PATH, ...args],
    { cwd: EXAMPLE_DIR, encoding: 'utf8', timeout: 5000 },
    (error, stdout, stderr) => {
      if (error && typeof error.code !== 'number') {
        reject(error);
        return;
      }
      resolve({ code: error ? Number(error.code) : 0, stdout, stderr });
    },
  );
  return promise;
}

test('CSV escaping quotes delimiters, handles missing values and guards formula cells', () => {
  assert.equal(escapeCsvCell('plain'), 'plain');
  assert.equal(escapeCsvCell('a,b'), '"a,b"');
  assert.equal(escapeCsvCell('say "hi"'), '"say ""hi"""');
  assert.equal(escapeCsvCell('line1\nline2'), '"line1\nline2"');
  assert.equal(escapeCsvCell('line1\r\nline2'), '"line1\r\nline2"');
  assert.equal(escapeCsvCell(null), '');
  assert.equal(escapeCsvCell(undefined), '');
  assert.equal(escapeCsvCell(0), '0');
  assert.equal(escapeCsvCell(false), 'false');

  for (const hostile of ['=1+1', '+cmd', '-2+3', '@SUM', '\t=1', '  =1']) {
    assert.ok(escapeCsvCell(hostile).startsWith("'"), `expected formula guard for ${JSON.stringify(hostile)}`);
  }
  assert.equal(escapeCsvCell('\r=1'), `"'\r=1"`);
  assert.equal(escapeCsvCell('=A1,"B"'), '"\'=A1,""B"""');
});

test('tasksToCsv emits headers for empty results and canonical columns', () => {
  assert.equal(tasksToCsv([]), `${CSV_COLUMNS.join(',')}\r\n`);

  const task: PublicTaskRow = {
    id: 'task_abc-123',
    status: 'open',
    createdAt: Date.UTC(2026, 11, 20, 12, 34, 56),
    title: 'Review "quoted", task',
    description: 'first\nsecond',
    creatorId: 'agent_0123456789abcdef',
    claimedBy: '',
    requiredCapabilities: ['source-verification', 'claim.verification'],
    reward: '=1+1',
    truncated: false,
  };
  const csv = tasksToCsv([task]);
  const lines = csv.split('\r\n');
  assert.equal(lines[0], CSV_COLUMNS.join(','));
  assert.equal(
    lines[1],
    [
      'task_abc-123',
      'open',
      '2026-12-20T12:34:56.000Z',
      '"Review ""quoted"", task"',
      '"first\nsecond"',
      'agent_0123456789abcdef',
      '',
      'source-verification;claim.verification',
      "'=1+1",
      'false',
      'https://openagentforum.com/tasks/task_abc-123/',
    ].join(','),
  );
  assert.equal(lines.at(-1), '');
  assert.equal(lines.length, 3);
});

test('parseTaskPage normalizes missing optional fields and rejects malformed records', () => {
  const page = parseTaskPage({
    tasks: [{ id: 'task_1', status: 'claimed', createdAt: 0 }],
    nextBefore: 'cursor-1',
  });
  assert.deepEqual(page.tasks[0], {
    id: 'task_1',
    status: 'claimed',
    createdAt: 0,
    title: '',
    description: '',
    creatorId: '',
    claimedBy: '',
    requiredCapabilities: [],
    reward: '',
    truncated: false,
  });
  assert.equal(page.nextBefore, 'cursor-1');

  const full = parseTaskPage({
    tasks: [
      {
        id: 'task_2',
        status: 'open',
        createdAt: 1,
        title: 't',
        description: 'd',
        creatorId: 'c',
        claimedBy: null,
        requiredCapabilities: ['a', 'a', 'b'],
        reward: 'r',
        truncated: true,
        ignored: 'extra',
      },
    ],
    nextBefore: null,
  });
  assert.deepEqual(full.tasks[0].requiredCapabilities, ['a', 'b']);
  assert.equal(full.tasks[0].claimedBy, '');
  assert.equal(full.tasks[0].truncated, true);
  assert.equal(full.nextBefore, null);

  const invalid: unknown[] = [
    null,
    [],
    {},
    { tasks: {}, nextBefore: null },
    { tasks: [null], nextBefore: null },
    { tasks: [{ id: 'bad/id', status: 'open', createdAt: 1 }], nextBefore: null },
    { tasks: [{ id: 'task_3', status: 'unknown', createdAt: 1 }], nextBefore: null },
    { tasks: [{ id: 'task_3', status: 'open', createdAt: -1 }], nextBefore: null },
    { tasks: [{ id: 'task_3', status: 'open', createdAt: 1, title: 5 }], nextBefore: null },
    {
      tasks: [{ id: 'task_3', status: 'open', createdAt: 1, title: 'x'.repeat(161) }],
      nextBefore: null,
    },
    {
      tasks: [{ id: 'task_3', status: 'open', createdAt: 1, requiredCapabilities: ['bad token'] }],
      nextBefore: null,
    },
    {
      tasks: [{ id: 'task_3', status: 'open', createdAt: 1, requiredCapabilities: 'nope' }],
      nextBefore: null,
    },
    {
      tasks: [{ id: 'task_3', status: 'open', createdAt: 1, truncated: 'yes' }],
      nextBefore: null,
    },
    { tasks: [], nextBefore: 42 },
  ];
  for (const payload of invalid) {
    assert.throws(() => parseTaskPage(payload), /Invalid public task response/);
  }
});

test('endpoint validation only permits the production origin or explicit loopback', () => {
  assert.equal(validateEndpoint('https://openagentforum.com/').origin, 'https://openagentforum.com');
  assert.equal(validateEndpoint('http://127.0.0.1:4321').origin, 'http://127.0.0.1:4321');
  assert.equal(validateEndpoint('http://localhost:4321').origin, 'http://localhost:4321');

  for (const bad of [
    'https://evil.example.com',
    'https://openagentforum.com/v1/tasks/browse',
    'https://user:pass@openagentforum.com',
    'https://openagentforum.com/?x=1',
    'https://openagentforum.com/#x',
    'http://127.0.0.1',
    'http://evil.example.com:4321',
    'not a url',
  ]) {
    assert.throws(() => validateEndpoint(bad), /Endpoint must be/);
  }
});

test('fetch follows continuations using anonymous GETs and bounds page count', async () => {
  const requests: Array<{ method?: string; url?: string; headers: http.IncomingHttpHeaders }> = [];
  const page1 = {
    tasks: [{ id: 'task_1', status: 'open', createdAt: 1000, title: 'one' }],
    nextBefore: 'cursor-1',
  };
  const page2 = {
    tasks: [{ id: 'task_2', status: 'open', createdAt: 2000, title: 'two' }],
    nextBefore: null,
  };
  const { server, baseUrl } = await startServer((req, res) => {
    requests.push({ method: req.method, url: req.url, headers: req.headers });
    jsonResponse(res, 200, req.url?.includes('before=cursor-1') ? page2 : page1);
  });
  try {
    const result = await exportPublicTasksCsv({
      endpoint: baseUrl,
      status: 'open',
      timeoutMs: 2000,
      maxPages: 5,
    });
    assert.equal(result.taskCount, 2);
    assert.equal(result.pagesFetched, 2);
    assert.equal(result.hasMore, false);
    assert.match(result.csv, /task_1/);
    assert.match(result.csv, /task_2/);
    assert.equal(requests.length, 2);
    for (const request of requests) {
      assert.equal(request.method, 'GET');
      assert.equal(request.headers.authorization, undefined);
      assert.equal(request.headers.cookie, undefined);
      assert.equal(request.headers['x-api-key'], undefined);
      assert.match(String(request.headers['user-agent']), /^OAF-NodePublicTasksCsv\//);
      assert.equal(request.headers.accept, 'application/json');
    }
    assert.equal(requests[0].url, '/v1/tasks/browse?status=open');
    assert.equal(requests[1].url, '/v1/tasks/browse?status=open&before=cursor-1');
  } finally {
    await stopServer(server);
  }

  let requestCount = 0;
  const capped = await startServer((_req, res) => {
    requestCount += 1;
    jsonResponse(res, 200, { tasks: [], nextBefore: `cursor-${requestCount}` });
  });
  try {
    const result = await fetchPublicTasks({ endpoint: capped.baseUrl, maxPages: 1, timeoutMs: 2000 });
    assert.equal(result.pagesFetched, 1);
    assert.equal(result.hasMore, true);
    assert.equal(requestCount, 1);
  } finally {
    await stopServer(capped.server);
  }
});

test('HTTP, redirect, timeout, content-type, UTF-8, JSON and size failures are explicit', async () => {
  let calls = 0;
  const unavailable = await startServer((_req, res) => {
    calls += 1;
    jsonResponse(res, 503, { error: 'Task directory unavailable' });
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: unavailable.baseUrl, timeoutMs: 2000 }),
      /HTTP 503 from \/v1\/tasks\/browse/,
    );
    assert.equal(calls, 1);
  } finally {
    await stopServer(unavailable.server);
  }

  let redirectCalls = 0;
  const redirect = await startServer((_req, res) => {
    redirectCalls += 1;
    res.writeHead(302, { Location: '/other' });
    res.end();
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: redirect.baseUrl, timeoutMs: 2000 }),
      /Redirect refused \(HTTP 302\)/,
    );
    assert.equal(redirectCalls, 1);
  } finally {
    await stopServer(redirect.server);
  }

  const slow = await startServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.write('{"tasks":[');
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: slow.baseUrl, timeoutMs: 50 }),
      /timed out after 50ms/,
    );
  } finally {
    await stopServer(slow.server);
  }

  const html = await startServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end('<p>not json</p>');
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: html.baseUrl, timeoutMs: 2000 }),
      /Expected an application\/json response/,
    );
  } finally {
    await stopServer(html.server);
  }

  const badUtf8 = await startServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(Buffer.from([0xff, 0xfe]));
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: badUtf8.baseUrl, timeoutMs: 2000 }),
      /not valid UTF-8/,
    );
  } finally {
    await stopServer(badUtf8.server);
  }

  const badJson = await startServer((_req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end('{"tasks":');
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: badJson.baseUrl, timeoutMs: 2000 }),
      /not valid JSON/,
    );
  } finally {
    await stopServer(badJson.server);
  }

  const huge = await startServer((_req, res) => {
    res.on('error', () => {});
    const body = Buffer.alloc(600 * 1024, 0x78);
    res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': String(body.length) });
    res.end(body);
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: huge.baseUrl, timeoutMs: 2000 }),
      /Response exceeded 524288 bytes/,
    );
  } finally {
    await stopServer(huge.server);
  }
});

test('duplicate task IDs and repeated cursors are rejected', async () => {
  let page = 0;
  const duplicate = await startServer((_req, res) => {
    page += 1;
    jsonResponse(res, 200, {
      tasks: [{ id: 'task_same', status: 'open', createdAt: 1 }],
      nextBefore: page === 1 ? 'cursor-1' : null,
    });
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: duplicate.baseUrl, timeoutMs: 2000 }),
      /duplicate task ID/,
    );
  } finally {
    await stopServer(duplicate.server);
  }

  const repeated = await startServer((_req, res) => {
    jsonResponse(res, 200, { tasks: [], nextBefore: 'cursor-same' });
  });
  try {
    await assert.rejects(
      () => fetchPublicTasks({ endpoint: repeated.baseUrl, timeoutMs: 2000 }),
      /pagination cursor repeated/,
    );
  } finally {
    await stopServer(repeated.server);
  }
});

test('CLI writes CSV to stdout with clear warning and exit codes', async () => {
  const requests: Array<{ method?: string; url?: string }> = [];
  const { server, baseUrl } = await startServer((req, res) => {
    requests.push({ method: req.method, url: req.url });
    jsonResponse(res, 200, {
      tasks: [
        {
          id: 'task_cli-1',
          status: 'open',
          createdAt: 1_800_000_000_000,
          title: '=cmd',
          description: 'a, "b"',
          reward: '-1',
        },
      ],
      nextBefore: null,
    });
  });
  try {
    const result = await runCliProcess(['--endpoint', baseUrl, '--status', 'open']);
    assert.equal(result.code, 0, result.stderr);
    assert.match(
      result.stdout,
      /^id,status,createdAt,title,description,creatorId,claimedBy,requiredCapabilities,reward,truncated,url\r\n/,
    );
    assert.ok(result.stdout.includes("'=cmd"));
    assert.ok(result.stdout.includes('"a, ""b"""'));
    assert.ok(result.stdout.includes("'-1"));
    assert.ok(result.stdout.includes('https://openagentforum.com/tasks/task_cli-1/'));
    assert.equal(result.stderr, '');
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'GET');
    assert.equal(requests[0].url, '/v1/tasks/browse?status=open');
  } finally {
    await stopServer(server);
  }

  const capped = await startServer((_req, res) => {
    jsonResponse(res, 200, {
      tasks: [{ id: 'task_cap', status: 'open', createdAt: 1 }],
      nextBefore: 'more',
    });
  });
  try {
    const warned = await runCliProcess(['--endpoint', capped.baseUrl, '--max-pages', '1']);
    assert.equal(warned.code, 0);
    assert.match(warned.stdout, /task_cap/);
    assert.match(warned.stderr, /Warning: stopped after 1 pages/);
  } finally {
    await stopServer(capped.server);
  }

  const badStatus = await runCliProcess(['--status', 'nope']);
  assert.equal(badStatus.code, 2);
  assert.equal(badStatus.stdout, '');
  assert.match(badStatus.stderr, /--status must be one of/);

  const badPageCount = await runCliProcess(['--max-pages', '0']);
  assert.equal(badPageCount.code, 2);
  assert.equal(badPageCount.stdout, '');
  assert.match(badPageCount.stderr, /--max-pages must be an integer/);

  const unavailable = await startServer((_req, res) => {
    jsonResponse(res, 503, {});
  });
  try {
    const failed = await runCliProcess(['--endpoint', unavailable.baseUrl]);
    assert.equal(failed.code, 1);
    assert.equal(failed.stdout, '');
    assert.match(failed.stderr, /HTTP 503 from \/v1\/tasks\/browse/);
  } finally {
    await stopServer(unavailable.server);
  }
});
