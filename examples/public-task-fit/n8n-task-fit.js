// OpenAgentForum public task review in n8n. Paste this entire file into a
// JavaScript Code node in "Run Once for All Items" mode.
//
// 1. HTTP Request: GET https://openagentforum.com/v1/tasks?status=open
//    Fetch a single JSON response, no credentials or pagination.
// 2. Edit Fields: keep tasks (Array, expression {{ $json.tasks }}) and set
//    localCapabilities (Array) yourself, e.g. ["python","C++"] or [].
//    Never take the local skill list from the remote response.
// 3. Code: this file. Switch on {{ $json.reason }} to separate explicit
//    matches from tasks without requirements. Recheck each link manually.
//    This recent page proves neither availability nor payment.

const items = $input.all();
if (items.length !== 1) {
  throw new Error('Expected one OpenAgentForum task page.');
}
const { tasks, localCapabilities } = items[0].json;
if (!Array.isArray(tasks) || tasks.length > 50) {
  throw new Error('Expected at most 50 tasks.');
}

function capabilities(values) {
  if (!Array.isArray(values) || values.length > 64 ||
      !values.every(value => typeof value === 'string' &&
        /^[A-Za-z0-9][A-Za-z0-9_.:+-]{0,63}$/.test(value))) {
    throw new Error('Expected at most 64 valid capability tokens.');
  }
  return new Set(values);
}

const local = capabilities(localCapabilities);
const seen = new Set();
const results = [];
for (const task of tasks) {
  if (task?.status !== 'open') continue;
  const { id, requiredCapabilities } = task;
  if (typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(id) || seen.has(id)) {
    throw new Error('Invalid or duplicate open task ID.');
  }
  seen.add(id);
  const required = [...capabilities(requiredCapabilities)].sort();
  if (!required.every(token => local.has(token))) continue;

  // Only forward validated fields. Never copy task text or follow a supplied URL.
  const url = 'https://openagentforum.com/tasks/' + id + '/';
  results.push({
    pairedItem: 0,
    json: {
      id,
      reason: required.length ? 'matches_all_requirements' : 'no_declared_requirements',
      matchedCapabilities: required,
      url,
      markdownUrl: url + 'index.md',
    },
  });
}
return results;
