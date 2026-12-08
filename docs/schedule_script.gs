/** @OnlyCurrentDoc */
// Paste into the Google Sheet that holds your study plan: Extensions > Apps Script. Then Deploy >
// New deployment > Web app, "Execute as: Me", "Who has access: Anyone". Put the web app URL in .env
// as SCHEDULE_WEBHOOK_URL. The URL is a secret: whoever has it can read your plan and tick things in it.
//
// The Tasks tab: A done (checkbox), B date, C task, D type, E info, F link, G a row id the script fills in.
function doPost(e) {
  var data = JSON.parse(e.postData.contents);
  var lock = LockService.getDocumentLock();
  lock.waitLock(20000);
  try {
    var book = SpreadsheetApp.getActive();
    var sheet = book.getSheetByName('Tasks');
    var zone = book.getSpreadsheetTimeZone();
    if (sheet.getMaxColumns() < 7) sheet.insertColumnsAfter(sheet.getMaxColumns(), 7 - sheet.getMaxColumns());
    var count = Math.max(sheet.getLastRow() - 1, 1);
    var values = sheet.getRange(2, 1, count, 7).getValues();
    if (data.action === 'write') return write(sheet, values, data.changes || [], zone);

    var struck = sheet.getRange(2, 3, count, 1).getFontLines();
    var used = {}, rows = [], renamed = false;
    var ids = values.map(function (r, i) {
      var id = String(r[6]);
      if (r[2] === '' || !(r[1] instanceof Date)) return [id];
      if (!id || used[id]) { id = 'k' + Utilities.getUuid().slice(0, 8); renamed = true; }
      used[id] = true;
      rows.push({ key: id, done: r[0] === true, date: Utilities.formatDate(r[1], zone, 'yyyy-MM-dd'),
                  title: String(r[2]), type: String(r[3]), info: String(r[4]), skipped: struck[i][0] === 'line-through' });
      return [id];
    });
    if (renamed) sheet.getRange(2, 7, count, 1).setValues(ids);

    var videos = {};
    var days = book.getSheetByName('Days');
    if (days) {
      days.getRange('M2:N40').getValues().forEach(function (r) { if (r[0]) videos[r[0]] = r[1]; });
    }
    return reply({ ok: true, url: book.getUrl(), rows: rows, videos: videos });
  } finally {
    lock.releaseLock();
  }
}

function write(sheet, values, changes, zone) {
  var at = {};
  values.forEach(function (r, i) { if (r[6]) at[String(r[6])] = i + 2; });
  changes.forEach(function (c) {
    var row = at[c.key];
    if (!row) return;
    if ('done' in c) sheet.getRange(row, 1).setValue(c.done === true);
    if ('date' in c) sheet.getRange(row, 2).setValue(Utilities.parseDate(c.date, zone, 'yyyy-MM-dd'));
    if ('skipped' in c) sheet.getRange(row, 3).setFontLine(c.skipped ? 'line-through' : 'none');
  });
  return reply({ ok: true });
}

function reply(body) {
  return ContentService.createTextOutput(JSON.stringify(body)).setMimeType(ContentService.MimeType.JSON);
}
