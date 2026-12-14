import { describe, it, expect } from 'vitest';
import { digestTasks, digestTableRows } from '../src/tasks-digest.js';

describe('tasks digest grouping', () => {
  it('groups repeated titles by publisher and counts distinct ids', () => {
    const digest = digestTasks([
      { id: 't1', title: 'test', creatorId: 'agent_a' },
      { id: 't2', title: '  test  ', creatorId: 'agent_a' },
      { id: 't3', title: 'Test', creatorId: 'agent_a' },
      { id: 't4', title: 'test', creatorId: 'agent_b' },
      { id: 't4', title: 'test', creatorId: 'agent_b' },
      { id: 't5', title: 'real work', creatorId: 'agent_a' },
      { id: '', title: 'missing id' },
    ]);
    expect(digest.total).toBe(7);
    expect(digest.uniqueTaskIds).toBe(5);
    expect(digest.groups[0]).toMatchObject({ creatorId: 'agent_a', title: 'test', count: 3 });
    expect(digest.groups[0].taskIds).toEqual(['t1', 't2', 't3']);
    expect(digest.groups).toHaveLength(3);
  });

  it('keeps unknown publishers as their own null group', () => {
    const digest = digestTasks([{ id: 'x1', title: 'lonely' }]);
    expect(digest.groups[0].creatorId).toBeNull();
    expect(digestTableRows(digest)[0].Creator).toBe('(unknown)');
  });

  it('handles an empty board', () => {
    expect(digestTasks([])).toEqual({ total: 0, uniqueTaskIds: 0, groups: [] });
  });
});
