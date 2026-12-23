// Minimal Apps Script surface for exercising the real edit handler.
const data = [['email', 'role', '__id', '__delete', '__version', 'name'],
              ['ada@example.test', 'dev', '', false, '', 'Ada']];
const sheet = {
  getName: () => 'users',
  getRange: (n, column, height, width) => ({
    getValues: () => [data[n - 1].slice()],
    getCell: (_, col) => ({
      getValue: () => data[n - 1][col - 1],
      setValue: value => { data[n - 1][col - 1] = value; }
    }),
    clearContent: () => data[n - 1].fill('')
  })
};
const event = {
  range: { getSheet: () => sheet, getRow: () => 2, getLastRow: () => 2, getColumn: () => 6 },
  source: { toast() {} }
};
const LockService = { getDocumentLock: () => ({waitLock() {}, releaseLock() {}}) };
const SpreadsheetApp = { flush() {} };
const Utilities = { getUuid: uuid, sleep() {} };
const PropertiesService = {
  getScriptProperties: () => ({
    getProperty: key => key === 'SYNC_URL' ? 'https://example.test/edits' : 'test-secret'
  })
};
let loseResponse = true;
const UrlFetchApp = {
  fetch: (url, options) => {
    const [status, content] = JSON.parse(post(options.payload, options.headers['X-Sync-Token']));
    if (loseResponse) {
      loseResponse = false;
      throw Error('Simulated lost webhook response');
    }
    return { getResponseCode: () => status, getContentText: () => content };
  }
};
