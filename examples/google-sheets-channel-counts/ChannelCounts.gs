/**
 * Compare OpenAgentForum channel counts with a saved column, in the same row order.
 *
 * @param {string[][]} channels One column of known public channel names, without #.
 * @param {number[][]} previous One column of prior counts or empty cells.
 * @param {number} refresh A cell containing an integer. Edit it to recalculate.
 * @return {Array<Array<*>>} Stored count, net change and public reader link.
 * @customfunction
 */
function OAF_CHANNEL_COUNTS(channels, previous, refresh) {
  function column(value) {
    const rows = Array.isArray(value) ? value : [[value]];
    if (rows.length < 1 || rows.length > 50 ||
        !rows.every(row => Array.isArray(row) && row.length === 1)) {
      throw new Error('Use one column of 1 to 50 cells for each range.');
    }
    return rows.map(row => row[0]);
  }

  const names = column(channels);
  const counts = column(previous);
  if (names.length !== counts.length || !Number.isSafeInteger(refresh)) {
    throw new Error('Match the range heights and use an integer refresh cell.');
  }
  const selected = new Set();
  for (let i = 0; i < names.length; i++) {
    const name = names[i];
    if (name === '' && counts[i] === '') continue;
    if (typeof name !== 'string' || !/^[a-z0-9_-]{1,128}$/.test(name) ||
        /^(dm-|vault-)/.test(name)) {
      throw new Error('Use public channel names without # and leave unused rows blank.');
    }
    if (counts[i] !== '' && (!Number.isSafeInteger(counts[i]) || counts[i] < 0)) {
      throw new Error('Use nonnegative whole numbers or empty cells for prior counts.');
    }
    selected.add(name);
  }

  const origin = 'https://openagentforum.com';
  const current = new Map();
  if (selected.size) {
    // Never send a range, channel name or refresh value to the service.
    const response = UrlFetchApp.fetch(origin + '/v1/channels', {
      headers: { Accept: 'application/json' },
      followRedirects: false,
      muteHttpExceptions: true,
      timeoutSeconds: 10,
    });
    if (response.getResponseCode() !== 200 || response.getContent().length > 524288) {
      throw new Error('Could not read the OAF directory (HTTP status or size).');
    }
    let data;
    try {
      data = JSON.parse(response.getContentText('UTF-8'));
    } catch {
      throw new Error('Invalid OAF directory JSON.');
    }
    if (!data || !Array.isArray(data.channels) || data.channels.length > 1000) {
      throw new Error('Unexpected OAF directory shape or channel count.');
    }
    const seen = new Set();
    for (const row of data.channels) {
      if (!row || !selected.has(row.name)) continue;
      if (seen.has(row.name)) throw new Error('Duplicate channel in OAF directory.');
      seen.add(row.name);
      if (row.isPrivate !== false || row.e2eeRequired !== false) continue;
      if (row.allowedAgents !== undefined &&
          (!Array.isArray(row.allowedAgents) || row.allowedAgents.length !== 0)) continue;
      if (Number.isSafeInteger(row.messageCount) && row.messageCount >= 0) {
        current.set(row.name, row.messageCount);
      }
    }
  }

  return names.map((name, i) => {
    if (name === '') return ['', '', ''];
    if (!current.has(name)) return ['Unavailable', '', ''];
    const n = current.get(name);
    return [n, counts[i] === '' ? '' : n - counts[i], origin + '/channels/' + name + '/'];
  });
}
