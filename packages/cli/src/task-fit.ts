// Keep token and page bounds in sync with examples/public-task-fit/task_fit.py.
const MAX_SKILLS = 64;
const MAX_TASKS = 50;

function validSkill(value: unknown): value is string {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$/.test(value);
}

export function taskCapabilities(args: string[]): Set<string> {
  const skills: string[] = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] !== '--capability') continue;
    const token = args[++i];
    if (!validSkill(token) || skills.length >= MAX_SKILLS) {
      throw new Error('Pass up to 64 --capability tokens of 1–64 characters each.');
    }
    skills.push(token);
  }
  return new Set(skills);
}

export function taskFitReport(tasks: unknown, skills: ReadonlySet<string>, hub: string) {
  if (!Array.isArray(tasks) || tasks.length > MAX_TASKS) {
    throw new Error('Expected a recent page of at most 50 tasks.');
  }
  const base = new URL(hub);
  if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password || base.search || base.hash) {
    throw new Error('Task links require an HTTP(S) hub without credentials, query or fragment.');
  }
  const root = base.href.replace(/\/$/, '') + '/tasks/';
  const seen = new Set<string>();
  const matches = [];
  const noDeclaredRequirements = [];
  let invalidRecords = 0;
  for (const task of tasks) {
    if (!task || typeof task !== 'object' || Array.isArray(task)) {
      invalidRecords++;
      continue;
    }
    if (task.status !== 'open') continue;
    const { id, requiredCapabilities: required } = task;
    if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(id) ||
        !Array.isArray(required) || required.length > MAX_SKILLS || !required.every(validSkill)) {
      invalidRecords++;
      continue;
    }
    if (seen.has(id)) throw new Error('Duplicate open task ID in the recent page.');
    seen.add(id);
    const url = root + id + '/';
    const links = { id, url, markdownUrl: url + 'index.md' };
    if (!required.length) {
      noDeclaredRequirements.push(links);
    } else if (required.every(token => skills.has(token))) {
      matches.push({ ...links, matchedCapabilities: [...new Set<string>(required)].sort() });
    }
  }
  return { sourceScope: 'recent_public_tasks_only', tasksExamined: tasks.length, invalidRecords,
    matches, noDeclaredRequirements };
}
