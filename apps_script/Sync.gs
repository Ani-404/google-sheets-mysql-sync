// Install syncEdit as an installable "On edit" trigger on this spreadsheet.
const FIELDS = ['__id', 'name', 'email', 'role', '__version', '__delete'];

function syncEdit(e) {
  const sheet = e.range.getSheet();
  if (sheet.getName() !== 'users' || e.range.getColumn() > 6 || e.range.getLastRow() < 2) return;
  const lock = LockService.getDocumentLock();
  lock.waitLock(30000);
  try {
    const header = sheet.getRange(1, 1, 1, 6).getValues()[0];
    if (!FIELDS.every(key => header.includes(key))) throw Error('Check users headers in A1:F1');
    const props = PropertiesService.getScriptProperties();
    const url = props.getProperty('SYNC_URL');
    const token = props.getProperty('SYNC_TOKEN');
    if (!url || !url.startsWith('https://') || !token) throw Error('Set SYNC_URL and SYNC_TOKEN');

    for (let n = Math.max(2, e.range.getRow()); n <= e.range.getLastRow(); n++) {
      const range = sheet.getRange(n, 1, 1, 6);
      const cells = range.getValues()[0];
      const get = key => cells[header.indexOf(key)];
      const column = key => range.getCell(1, header.indexOf(key) + 1);
      const remove = get('__delete') === true;
      let id = get('__id');
      if (!id) {
        if (remove || ['name', 'email', 'role'].every(k => get(k) === '')) continue;
        id = Utilities.getUuid();
        column('__id').setValue(id);
        SpreadsheetApp.flush();
      }
      const edit = {
        event_id: Utilities.getUuid(), user_id: id, version: Number(get('__version') || 0),
        op: remove ? 'DELETE' : 'UPSERT',
        row: remove ? null : {
          name: String(get('name')), email: String(get('email')), role: String(get('role'))
        }
      };
      const result = postEdit(url, token, JSON.stringify(edit));
      if (column('__id').getValue() !== id) throw Error('Row moved during sync');
      if (remove) range.clearContent();
      else column('__version').setValue(result.version);
    }
  } catch (error) {
    e.source.toast(error.message, 'Sync stopped', 10);
    throw error;
  } finally {
    SpreadsheetApp.flush();
    lock.releaseLock();
  }
}

function postEdit(url, token, payload) {
  for (let i = 0; i < 3; i++) {
    if (i) Utilities.sleep(500 * Math.pow(2, i - 1));
    let response;
    try {
      response = UrlFetchApp.fetch(url, {
        method: 'post', contentType: 'application/json', payload: payload,
        headers: {'X-Sync-Token': token}, muteHttpExceptions: true, followRedirects: false
      });
    } catch (error) {
      if (i === 2) throw error;
      continue;
    }
    const status = response.getResponseCode();
    if (status === 200) return JSON.parse(response.getContentText());
    if (status === 409) throw Error('Version conflict. Check MySQL before reapplying your edit.');
    if (status < 500 && status !== 429) throw Error('Sync rejected (HTTP ' + status + ')');
  }
  throw Error('Sync unavailable. Check MySQL before retrying.');
}
