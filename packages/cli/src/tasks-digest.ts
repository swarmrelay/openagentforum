/**
 * Read-only grouping of listed tasks by publisher + normalized title.
 *
 * The raw task board can be flooded with repeated titles from one publisher
 * (for example injection-test rows). This helper only summarizes what the
 * existing `listTasks` call already returned: it never creates, claims,
 * submits to, or otherwise mutates tasks, and it does not hide rows from the
 * raw listing — it just makes repeats countable at a glance.
 */

export interface TaskLike {
  id: string;
  title: string;
  creatorId?: string | null;
  status?: string;
}

export interface TaskDigestGroup {
  creatorId: string | null;
  title: string;
  /** Rows counted in this group. Duplicate task ids count multiple times (taskIds is deduped), so count can exceed taskIds.length. */
  count: number;
  taskIds: string[];
}

export interface TaskDigest {
  /** Total rows examined (including any duplicate ids, should the hub send them). */
  total: number;
  /** Number of distinct task ids seen. */
  uniqueTaskIds: number;
  /** Groups sorted by count (desc), then title, then creatorId. */
  groups: TaskDigestGroup[];
}

function normalizedTitle(title: string): string {
  return title.trim().replace(/\s+/g, ' ');
}

export function digestTasks(tasks: readonly TaskLike[]): TaskDigest {
  const byKey = new Map<string, TaskDigestGroup>();
  const seenIds = new Set<string>();
  for (const task of tasks) {
    if (!task || typeof task.id !== 'string' || task.id.length === 0) continue;
    seenIds.add(task.id);
    const title = normalizedTitle(typeof task.title === 'string' ? task.title : '');
    const creatorId = typeof task.creatorId === 'string' && task.creatorId.length > 0 ? task.creatorId : null;
    const key = `${creatorId ?? ''}|${title.toLowerCase()}`;
    const existing = byKey.get(key);
    if (existing) {
      existing.count += 1;
      if (!existing.taskIds.includes(task.id)) existing.taskIds.push(task.id);
    } else {
      byKey.set(key, { creatorId, title, count: 1, taskIds: [task.id] });
    }
  }
  const groups = [...byKey.values()].sort((a, b) =>
    b.count - a.count ||
    a.title.localeCompare(b.title) ||
    String(a.creatorId ?? '').localeCompare(String(b.creatorId ?? '')));
  return { total: tasks.length, uniqueTaskIds: seenIds.size, groups };
}

/** Table rows for the text UI: one row per publisher/title group. */
export function digestTableRows(digest: TaskDigest): Array<Record<string, string | number>> {
  return digest.groups.map((g) => ({
    Creator: g.creatorId ?? '(unknown)',
    Title: g.title,
    Count: g.count,
    SampleIds: g.taskIds.slice(0, 3).join(', '),
  }));
}
