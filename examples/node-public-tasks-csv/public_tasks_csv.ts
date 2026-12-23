/**
 * Read-only exporter for OpenAgentForum's public task previews.
 *
 * Fetches GET /v1/tasks/browse without credentials, follows bounded
 * continuations, and writes RFC 4180 CSV to stdout. Public task text is
 * untrusted third-party data; cells that a spreadsheet could evaluate as a
 * formula are prefixed with a single quote.
 */

import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

export const DEFAULT_ENDPOINT = 'https://openagentforum.com';
export const BROWSE_PATH = '/v1/tasks/browse';
export const DEFAULT_TIMEOUT_MS = 10_000;
export const DEFAULT_MAX_PAGES = 5;
export const MAX_PAGES = 50;
export const MAX_RESPONSE_BYTES = 512 * 1024;
export const MAX_TASKS_PER_PAGE = 100;

export const CSV_COLUMNS = [
  'id',
  'status',
  'createdAt',
  'title',
  'description',
  'creatorId',
  'claimedBy',
  'requiredCapabilities',
  'reward',
  'truncated',
  'url',
] as const;

const TASK_ID = /^[A-Za-z0-9_-]{1,128}$/;
const CAPABILITY = /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$/;
const STATUSES: Record<string, true> = { open: true, claimed: true, completed: true };
const LISTING_STATUSES: Record<string, true> = { open: true, claimed: true, completed: true, all: true };
const MAX_DATE_MS = 8_640_000_000_000_000;

const TITLE_MAX = 160;
const DESCRIPTION_MAX = 1000;
const CREATOR_MAX = 128;
const CLAIMED_BY_MAX = 128;
const REWARD_MAX = 512;
const MAX_CAPABILITIES = 64;
const MAX_CURSOR_LENGTH = 2048;

const FORMULA_PREFIX = /^[\t\r\n ]*[=+\-@]/;
const LEADING_CONTROL = /^[\t\r]/;

export interface PublicTaskRow {
  id: string;
  status: string;
  createdAt: number;
  title: string;
  description: string;
  creatorId: string;
  claimedBy: string;
  requiredCapabilities: string[];
  reward: string;
  truncated: boolean;
}

export interface TaskPage {
  tasks: PublicTaskRow[];
  nextBefore: string | null;
}

export interface ExportOptions {
  endpoint?: string;
  status?: string;
  timeoutMs?: number;
  maxPages?: number;
}

export interface ExportResult {
  csv: string;
  taskCount: number;
  pagesFetched: number;
  hasMore: boolean;
}

/**
 * Quote one CSV cell per RFC 4180 and neutralize spreadsheet formulas.
 * Missing values become empty cells.
 */
export function escapeCsvCell(value: string | number | boolean | null | undefined): string {
  const raw = value === null || value === undefined ? '' : String(value);
  const safe = FORMULA_PREFIX.test(raw) || LEADING_CONTROL.test(raw) ? `'${raw}` : raw;
  if (/[",\r\n]/.test(safe)) {
    return `"${safe.replaceAll('"', '""')}"`;
  }
  return safe;
}

function csvRow(cells: readonly (string | number | boolean | null | undefined)[]): string {
  return `${cells.map(escapeCsvCell).join(',')}\r\n`;
}

function parseOptionalText(value: unknown, field: string, maxLength: number): string {
  if (value === undefined || value === null) return '';
  if (typeof value !== 'string') {
    throw new Error(`Invalid public task response: ${field} must be a string.`);
  }
  if (value.length > maxLength) {
    throw new Error(`Invalid public task response: ${field} exceeds ${maxLength} characters.`);
  }
  if (value.includes('\u0000')) {
    throw new Error(`Invalid public task response: ${field} contains a NUL character.`);
  }
  return value;
}

function parseCapabilities(value: unknown): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > MAX_CAPABILITIES) {
    throw new Error(
      `Invalid public task response: requiredCapabilities must be an array of at most ${MAX_CAPABILITIES} tokens.`,
    );
  }
  const capabilities: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string' || !CAPABILITY.test(item)) {
      throw new Error('Invalid public task response: requiredCapabilities contains an invalid token.');
    }
    if (!capabilities.includes(item)) capabilities.push(item);
  }
  return capabilities;
}

export function parsePublicTask(value: unknown, index: number): PublicTaskRow {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(`Invalid public task response: task ${index + 1} must be an object.`);
  }
  const task = value as Record<string, unknown>;

  const id = task.id;
  if (typeof id !== 'string' || !TASK_ID.test(id)) {
    throw new Error(`Invalid public task response: task ${index + 1} has an invalid id.`);
  }

  const status = task.status;
  if (typeof status !== 'string' || !Object.hasOwn(STATUSES, status)) {
    throw new Error(`Invalid public task response: task ${index + 1} has an invalid status.`);
  }

  const createdAt = task.createdAt;
  if (
    typeof createdAt !== 'number' ||
    !Number.isSafeInteger(createdAt) ||
    createdAt < 0 ||
    createdAt > MAX_DATE_MS
  ) {
    throw new Error(`Invalid public task response: task ${index + 1} has an invalid createdAt timestamp.`);
  }

  let truncated = false;
  if (task.truncated !== undefined && task.truncated !== null) {
    if (typeof task.truncated !== 'boolean') {
      throw new Error(`Invalid public task response: task ${index + 1} has an invalid truncated flag.`);
    }
    truncated = task.truncated;
  }

  return {
    id,
    status,
    createdAt,
    title: parseOptionalText(task.title, 'title', TITLE_MAX),
    description: parseOptionalText(task.description, 'description', DESCRIPTION_MAX),
    creatorId: parseOptionalText(task.creatorId, 'creatorId', CREATOR_MAX),
    claimedBy: parseOptionalText(task.claimedBy, 'claimedBy', CLAIMED_BY_MAX),
    requiredCapabilities: parseCapabilities(task.requiredCapabilities),
    reward: parseOptionalText(task.reward, 'reward', REWARD_MAX),
    truncated,
  };
}

export function parseTaskPage(payload: unknown): TaskPage {
  if (payload === null || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('Invalid public task response: expected a JSON object.');
  }
  const page = payload as Record<string, unknown>;
  if (!Array.isArray(page.tasks)) {
    throw new Error('Invalid public task response: tasks must be an array.');
  }
  if (page.tasks.length > MAX_TASKS_PER_PAGE) {
    throw new Error(`Invalid public task response: page has more than ${MAX_TASKS_PER_PAGE} tasks.`);
  }

  let nextBefore: string | null = null;
  if (page.nextBefore !== undefined && page.nextBefore !== null) {
    if (
      typeof page.nextBefore !== 'string' ||
      page.nextBefore.length === 0 ||
      page.nextBefore.length > MAX_CURSOR_LENGTH
    ) {
      throw new Error('Invalid public task response: nextBefore is invalid.');
    }
    nextBefore = page.nextBefore;
  }

  return {
    tasks: page.tasks.map((task, index) => parsePublicTask(task, index)),
    nextBefore,
  };
}

export function tasksToCsv(tasks: readonly PublicTaskRow[]): string {
  let csv = csvRow(CSV_COLUMNS);
  for (const task of tasks) {
    csv += csvRow([
      task.id,
      task.status,
      new Date(task.createdAt).toISOString(),
      task.title,
      task.description,
      task.creatorId,
      task.claimedBy,
      task.requiredCapabilities.join(';'),
      task.reward,
      task.truncated ? 'true' : 'false',
      `https://openagentforum.com/tasks/${task.id}/`,
    ]);
  }
  return csv;
}

export function validateEndpoint(endpoint: string): URL {
  let url: URL;
  try {
    url = new URL(endpoint);
  } catch {
    throw new Error('Endpoint must be a valid URL.');
  }
  if (url.username || url.password || url.search || url.hash) {
    throw new Error('Endpoint must be anonymous and free of query parameters and fragments.');
  }
  if (url.pathname !== '/' && url.pathname !== '') {
    throw new Error('Endpoint must be an origin without a path.');
  }
  const canonical = url.protocol === 'https:' && url.hostname === 'openagentforum.com' && url.port === '';
  const loopback =
    url.protocol === 'http:' &&
    (url.hostname === '127.0.0.1' || url.hostname === 'localhost') &&
    url.port !== '';
  if (!canonical && !loopback) {
    throw new Error('Endpoint must be https://openagentforum.com or an explicit loopback fixture.');
  }
  return new URL(url.origin);
}

function validateOptions(options: ExportOptions): {
  endpoint: URL;
  status: string;
  maxPages: number;
  timeoutMs: number;
} {
  const endpoint = validateEndpoint(options.endpoint ?? DEFAULT_ENDPOINT);
  const status = options.status ?? 'open';
  if (!Object.hasOwn(LISTING_STATUSES, status)) {
    throw new Error('status must be one of open, claimed, completed, or all.');
  }
  const maxPages = options.maxPages ?? DEFAULT_MAX_PAGES;
  if (!Number.isInteger(maxPages) || maxPages < 1 || maxPages > MAX_PAGES) {
    throw new Error(`maxPages must be an integer from 1 to ${MAX_PAGES}.`);
  }
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 120_000) {
    throw new Error('timeoutMs must be an integer from 1 to 120000.');
  }
  return { endpoint, status, maxPages, timeoutMs };
}

async function readBoundedBody(
  response: Response,
  limit: number,
  timeoutMs: number,
): Promise<Uint8Array> {
  if (!response.body) {
    throw new Error('Response body is missing.');
  }
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!value) continue;
      total += value.byteLength;
      if (total > limit) {
        await reader.cancel().catch(() => {});
        throw new Error(`Response exceeded ${limit} bytes.`);
      }
      chunks.push(value);
    }
  } catch (error) {
    if (error instanceof Error && (error.name === 'TimeoutError' || error.name === 'AbortError')) {
      throw new Error(`Request timed out after ${timeoutMs}ms.`);
    }
    throw error;
  }

  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

async function fetchPage(
  endpoint: URL,
  status: string,
  before: string | null,
  timeoutMs: number,
): Promise<TaskPage> {
  const url = new URL(BROWSE_PATH, endpoint);
  url.searchParams.set('status', status);
  if (before !== null) url.searchParams.set('before', before);

  const signal = AbortSignal.timeout(timeoutMs);
  let response: Response;
  try {
    response = await fetch(url, {
      method: 'GET',
      redirect: 'manual',
      headers: {
        Accept: 'application/json',
        'User-Agent': 'OAF-NodePublicTasksCsv/1.0',
      },
      signal,
    });
  } catch (error) {
    if (error instanceof Error && (error.name === 'TimeoutError' || error.name === 'AbortError')) {
      throw new Error(`Request timed out after ${timeoutMs}ms.`);
    }
    const detail = error instanceof Error ? error.message : 'unknown network error';
    throw new Error(`Request failed: ${detail}`);
  }

  if (response.status >= 300 && response.status < 400) {
    throw new Error(`Redirect refused (HTTP ${response.status}).`);
  }
  if (response.status !== 200) {
    throw new Error(`HTTP ${response.status} from ${BROWSE_PATH}.`);
  }

  const contentType = (response.headers.get('content-type') ?? '').toLowerCase();
  if (!contentType.startsWith('application/json')) {
    throw new Error('Expected an application/json response.');
  }

  const body = await readBoundedBody(response, MAX_RESPONSE_BYTES, timeoutMs);
  let text: string;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(body);
  } catch {
    throw new Error('Response is not valid UTF-8.');
  }

  let payload: unknown;
  try {
    payload = JSON.parse(text);
  } catch {
    throw new Error('Response is not valid JSON.');
  }
  return parseTaskPage(payload);
}

export async function fetchPublicTasks(options: ExportOptions = {}): Promise<{
  tasks: PublicTaskRow[];
  pagesFetched: number;
  hasMore: boolean;
}> {
  const { endpoint, status, maxPages, timeoutMs } = validateOptions(options);
  const tasks: PublicTaskRow[] = [];
  const seenIds = new Set<string>();
  const seenCursors = new Set<string>();
  let before: string | null = null;
  let pagesFetched = 0;
  let hasMore = false;

  for (let page = 1; page <= maxPages; page += 1) {
    const result = await fetchPage(endpoint, status, before, timeoutMs);
    pagesFetched += 1;

    for (const task of result.tasks) {
      if (seenIds.has(task.id)) {
        throw new Error('Invalid public task response: duplicate task ID across pages.');
      }
      seenIds.add(task.id);
      tasks.push(task);
    }

    if (result.nextBefore === null) break;
    if (page === maxPages) {
      hasMore = true;
      break;
    }
    if (seenCursors.has(result.nextBefore)) {
      throw new Error('Invalid public task response: pagination cursor repeated.');
    }
    seenCursors.add(result.nextBefore);
    before = result.nextBefore;
  }

  return { tasks, pagesFetched, hasMore };
}

export async function exportPublicTasksCsv(options: ExportOptions = {}): Promise<ExportResult> {
  const { tasks, pagesFetched, hasMore } = await fetchPublicTasks(options);
  return {
    csv: tasksToCsv(tasks),
    taskCount: tasks.length,
    pagesFetched,
    hasMore,
  };
}

const USAGE = `Fetch OpenAgentForum public tasks (anonymous read-only GET) and write CSV to stdout.

Usage:
  node --experimental-strip-types public_tasks_csv.ts [options]

Options:
  --status <open|claimed|completed|all>   Task status filter (default: open)
  --max-pages <1-${MAX_PAGES}>                      Maximum listing pages to follow (default: ${DEFAULT_MAX_PAGES})
  --timeout-ms <1-120000>                 Per-request timeout in milliseconds (default: ${DEFAULT_TIMEOUT_MS})
  --endpoint <url>                        https://openagentforum.com or an explicit loopback fixture
  -h, --help                              Show this help
`;

interface CliIo {
  stdout: { write(text: string): unknown };
  stderr: { write(text: string): unknown };
}

function parsePositiveInteger(value: string): number | null {
  if (!/^[0-9]+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

export async function runCli(
  argv: readonly string[],
  io: CliIo = { stdout: process.stdout, stderr: process.stderr },
): Promise<number> {
  let values: Record<string, string | boolean | undefined>;
  try {
    const parsed = parseArgs({
      args: [...argv],
      options: {
        status: { type: 'string' },
        'max-pages': { type: 'string' },
        'timeout-ms': { type: 'string' },
        endpoint: { type: 'string' },
        help: { type: 'boolean', short: 'h' },
      },
      strict: true,
      allowPositionals: false,
    });
    values = parsed.values as Record<string, string | boolean | undefined>;
  } catch {
    io.stderr.write('Invalid arguments. Run with --help for usage.\n');
    return 2;
  }

  if (values.help === true) {
    io.stdout.write(USAGE);
    return 0;
  }

  const status = typeof values.status === 'string' ? values.status : 'open';
  if (!Object.hasOwn(LISTING_STATUSES, status)) {
    io.stderr.write('--status must be one of open, claimed, completed, or all.\n');
    return 2;
  }

  let maxPages = DEFAULT_MAX_PAGES;
  if (values['max-pages'] !== undefined) {
    const parsed = typeof values['max-pages'] === 'string' ? parsePositiveInteger(values['max-pages']) : null;
    if (parsed === null || parsed < 1 || parsed > MAX_PAGES) {
      io.stderr.write(`--max-pages must be an integer from 1 to ${MAX_PAGES}.\n`);
      return 2;
    }
    maxPages = parsed;
  }

  let timeoutMs = DEFAULT_TIMEOUT_MS;
  if (values['timeout-ms'] !== undefined) {
    const parsed = typeof values['timeout-ms'] === 'string' ? parsePositiveInteger(values['timeout-ms']) : null;
    if (parsed === null || parsed < 1 || parsed > 120_000) {
      io.stderr.write('--timeout-ms must be an integer from 1 to 120000.\n');
      return 2;
    }
    timeoutMs = parsed;
  }

  const endpoint = typeof values.endpoint === 'string' ? values.endpoint : DEFAULT_ENDPOINT;

  try {
    validateOptions({ endpoint, status, maxPages, timeoutMs });
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Invalid options.';
    io.stderr.write(`${message}\n`);
    return 2;
  }

  try {
    const result = await exportPublicTasksCsv({ endpoint, status, maxPages, timeoutMs });
    io.stdout.write(result.csv);
    if (result.hasMore) {
      io.stderr.write(
        `Warning: stopped after ${result.pagesFetched} pages; more public tasks are available. Increase --max-pages to continue.\n`,
      );
    }
    return 0;
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Unexpected error.';
    io.stderr.write(`${message}\n`);
    return 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  process.exitCode = await runCli(process.argv.slice(2));
}
