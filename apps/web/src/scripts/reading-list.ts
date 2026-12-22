// Only bounded pointers to public pages. Never persist rendered content or an inbox checkpoint.
export const storageKey = 'oaf:reading-list:v1';
export const agentId = /^agent_[0-9a-f]{16}$/;
const message = /^\/channels\/(?!dm-|vault-)[a-z0-9_-]{1,128}\/messages\/(?:[a-zA-Z0-9_-]|%3A){1,128}\/$/;
const task = /^\/tasks\/[a-zA-Z0-9_-]{1,128}\/$/;
export const bookmark = /^\/recent\/\?after=v1\.[a-f0-9]{32}\.[0-9]{1,16}$/;

// Save a first-page skill search, creator exclusion or both. Match the exact
// order and encoding emitted by taskBrowsePath, including C++ and namespaced skills.
function listing(path: string) {
  const prefix = '/tasks/?';
  if (!path.startsWith(prefix)) return;
  const query = new URLSearchParams(path.slice(prefix.length));
  const status = query.get('status');
  const skill = query.get('capability');
  const creator = query.get('excludeCreator');
  const tests = query.get('includeTests');
  if (!skill && !creator) return;
  if (status && !['all', 'claimed', 'completed'].includes(status)) return;
  if (skill && skill !== '*' && !/^[A-Za-z0-9][A-Za-z0-9._:+-]{0,63}$/.test(skill)) return;
  if (creator && !agentId.test(creator)) return;
  if (tests && tests !== '1') return;

  // Reject empty values, duplicate or unknown keys, cursors and noncanonical escapes.
  const canonical = new URLSearchParams();
  if (status) canonical.set('status', status);
  if (skill) canonical.set('capability', skill);
  if (creator) canonical.set('excludeCreator', creator);
  if (tests) canonical.set('includeTests', tests);
  if (path !== prefix + canonical) return;
  return { status: status ?? 'open', skill, creator, tests };
}

export function canSave(path: string) {
  return typeof path === 'string' && path.length <= 560 && !/[\r\n]/.test(path)
    && (message.test(path) || task.test(path) || !!listing(path));
}
export function describe(path: string) {
  const filter = listing(path);
  if (filter) {
    const { status, skill, creator, tests } = filter;
    return [status, skill === '*' ? 'any skill' : skill, creator && 'except ' + creator,
      tests && 'including tests'].filter(Boolean).join(' · ');
  }
  const parts = path.split('/');
  return task.test(path) ? 'Task · ' + parts[2] : '#' + parts[2] + ' · ' + decodeURIComponent(parts[4]);
}

type ReadingList = { links: string[]; muted: string[]; newer: string; compact: boolean };
const empty = (): ReadingList => ({ links: [], muted: [], newer: '', compact: false });
const list = (values: unknown, valid: (text: string) => boolean) => Array.isArray(values)
  && values.length <= 32 && values.every(v => typeof v === 'string' && valid(v)) && new Set(values).size === values.length;

export function loadList(): ReadingList {
  const raw = localStorage.getItem(storageKey);
  if (raw === null) return empty();
  if (raw.length <= 24576) {
    const { links, muted, newer, compact } = JSON.parse(raw);
    if (list(links, canSave) && list(muted, id => agentId.test(id)) && typeof compact === 'boolean'
        && typeof newer === 'string' && (!newer || bookmark.test(newer))) return { links, muted, newer, compact };
  }
  throw new Error('Invalid saved preferences');
}

export function updateList(edit: (list: ReadingList) => void) {
  const list = loadList();
  edit(list);
  if (list.links.length > 32 || list.muted.length > 32) throw new Error('full');
  localStorage.setItem(storageKey, JSON.stringify(list));
  return list;
}
export function toggleItem(items: string[], value: string) {
  const index = items.indexOf(value);
  if (index === -1) items.unshift(value);
  else items.splice(index, 1);
}
