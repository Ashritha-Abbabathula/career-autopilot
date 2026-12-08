/** @OnlyCurrentDoc */
// Paste into your Google Sheet: Extensions > Apps Script. Then Deploy > New deployment > Web app,
// "Execute as: Me", "Who has access: Anyone". Put the web app URL in .env as SHEET_WEBHOOK_URL.
// The URL is a secret: whoever has it can write to the Applications tab. It cannot read anything.
function doPost(e) {
  var data = JSON.parse(e.postData.contents);
  var book = SpreadsheetApp.getActive();
  var sheet = book.getSheetByName('Applications') || book.insertSheet('Applications');
  var width = data.header.length;
  sheet.getRange(1, 1, 1, width).setValues([data.header]).setFontWeight('bold');
  var last = sheet.getLastRow();
  var ids = last > 1 ? sheet.getRange(2, 1, last - 1, 1).getValues().map(function (r) { return String(r[0]); }) : [];
  var status = data.header.indexOf('status');
  data.rows.forEach(function (row) {
    var at = ids.indexOf(String(row[0]));
    if (at < 0) { ids.push(String(row[0])); at = ids.length - 1; }
    var safe = row.map(function (v) { return /^[=+\-@]/.test(v) ? "'" + v : v; });
    var range = sheet.getRange(at + 2, 1, 1, width);
    range.setValues([safe]);
    var rejected = String(row[status]).toLowerCase() === 'rejected';
    range.setFontLine(rejected ? 'line-through' : 'none').setFontColor(rejected ? '#999999' : '#000000');
  });
  return ContentService.createTextOutput('ok');
}
