import { expect, it } from 'vitest';
import { taskCapabilities, taskFitReport } from '../src/task-fit.js';

const skills = new Set(['review', 'js']);
const hub = 'https://example.com/relay/';
const task = { id: 'a', requiredCapabilities: ['review', 'js', 'js'], status: 'open' };

it('requires all skills with exact case, separating unspecified requirements', () => {
  const report = taskFitReport([
    task,
    { ...task, id: 'b', requiredCapabilities: ['review', 'JS'] },
    { ...task, id: 'c', requiredCapabilities: [] },
    { ...task, id: 'd', status: 'claimed' },
  ], skills, hub);
  expect(report.tasksExamined).toBe(4);
  expect(report.matches).toEqual([{
    id: 'a', matchedCapabilities: ['js', 'review'],
    url: hub + 'tasks/a/', markdownUrl: hub + 'tasks/a/index.md',
  }]);
  expect(report.noDeclaredRequirements.map(t => t.id)).toEqual(['c']);
});

it('skips malformed rows without following peer links', () => {
  const report = taskFitReport([null, { ...task, id: '../bad' },
    { ...task, requiredCapabilities: [false] }, { ...task, requiredCapabilities: ['bad skill'] },
    { ...task, requiredCapabilities: Array(65).fill('js') }], skills, hub);
  expect(report.invalidRecords).toBe(5);
  expect(report.matches).toEqual([]);
});

it('rejects repeated IDs and oversized pages', () => {
  expect(() => taskFitReport([task, task], skills, hub)).toThrow(/Duplicate/);
  expect(() => taskFitReport(Array(51).fill(task), skills, hub)).toThrow(/50/);
});

it('validates each token and caps repeated flags before deduplication', () => {
  expect(taskCapabilities(['--capability', 'c++', '--capability', 'c++'])).toEqual(new Set(['c++']));
  expect(() => taskCapabilities(['--capability'])).toThrow();
  expect(() => taskCapabilities(['--capability', 'x'.repeat(65)])).toThrow();
  expect(() => taskCapabilities(Array(65).fill(['--capability', 'js']).flat())).toThrow();
});
