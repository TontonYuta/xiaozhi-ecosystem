/**
 * Xiaozhi <-> Google Drive / Sheets / Docs Bridge (Google Apps Script Web App)
 *
 * HƯỚNG DẪN DEPLOY (2 phút):
 * 1. Vào https://script.google.com -> Dự án mới (New Project).
 * 2. Dán toàn bộ file này vào Code.gs.
 * 3. Đổi SECRET_KEY bên dưới thành một chuỗi bí mật do bạn tự đặt.
 * 4. Bấm Triển khai (Deploy) -> Tùy chọn triển khai mới (New deployment)
 *    - Loại: Ứng dụng web (Web app)
 *    - Thực thi với tư cách: Tôi (Me)
 *    - Ai có quyền truy cập: Bất kỳ ai (Anyone)  [đã bảo vệ bằng SECRET_KEY]
 * 5. Cấp quyền Drive / Sheets / Docs khi Google hỏi, rồi copy Web App URL dán vào .env trên Termux.
 */

const SECRET_KEY = "CHANGE_ME_STRONG_SECRET";

function _json(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet(e) {
  return _json({ ok: true, service: "xiaozhi-google-bridge" });
}

function doPost(e) {
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    if (!SECRET_KEY) {
      return _json({ ok: false, error: "Chưa đặt SECRET_KEY" });
    }
    if (body.secret !== SECRET_KEY) {
      return _json({ ok: false, error: "Sai SECRET_KEY" });
    }

    const action = String(body.action || "");
    if (action === "drive_search") {
      return _json(_driveSearch(String(body.query || ""), Number(body.limit || 5)));
    }
    if (action === "sheet_append") {
      return _json(_sheetAppend(String(body.sheet_name || ""), body.values || []));
    }
    if (action === "sheet_read") {
      return _json(_sheetRead(String(body.sheet_name || ""), Number(body.rows || 5)));
    }
    if (action === "doc_append") {
      return _json(_docAppend(String(body.doc_name || ""), String(body.text || "")));
    }
    if (action === "doc_read") {
      return _json(_docRead(String(body.doc_name || ""), Number(body.max_chars || 800)));
    }
    return _json({ ok: false, error: "Action không hỗ trợ: " + action });
  } catch (err) {
    return _json({ ok: false, error: String(err) });
  }
}

function _escapeQuery(s) {
  return s.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

function _driveSearch(query, limit) {
  const q = query.trim();
  const maxItems = Math.max(1, Math.min(10, limit || 5));
  const search = q
    ? "title contains '" + _escapeQuery(q) + "' and trashed = false"
    : "trashed = false";
  const files = DriveApp.searchFiles(search);
  const items = [];
  while (files.hasNext() && items.length < maxItems) {
    const f = files.next();
    items.push({
      name: f.getName(),
      mime: f.getMimeType(),
      updated: Utilities.formatDate(f.getLastUpdated(), Session.getScriptTimeZone(), "dd/MM/yyyy HH:mm"),
      id: f.getId(),
    });
  }
  return { ok: true, count: items.length, files: items };
}

function _findOrCreateSpreadsheet(name, createIfMissing) {
  const clean = name.trim();
  const files = DriveApp.searchFiles(
    "title = '" + _escapeQuery(clean) + "' and mimeType = '" + MimeType.GOOGLE_SHEETS + "' and trashed = false"
  );
  if (files.hasNext()) {
    return SpreadsheetApp.openById(files.next().getId());
  }
  // Fallback: partial match
  const partial = DriveApp.searchFiles(
    "title contains '" + _escapeQuery(clean) + "' and mimeType = '" + MimeType.GOOGLE_SHEETS + "' and trashed = false"
  );
  if (partial.hasNext()) {
    return SpreadsheetApp.openById(partial.next().getId());
  }
  if (!createIfMissing) return null;
  return SpreadsheetApp.create(clean);
}

function _sheetAppend(sheetName, values) {
  if (!sheetName.trim()) return { ok: false, error: "Thiếu tên bảng tính" };
  const ss = _findOrCreateSpreadsheet(sheetName, true);
  const sheet = ss.getSheets()[0];
  const now = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "dd/MM/yyyy HH:mm");
  const row = [now].concat(Array.isArray(values) ? values : [String(values)]);
  sheet.appendRow(row);
  return { ok: true, sheet_name: ss.getName(), appended: row };
}

function _sheetRead(sheetName, rowsCount) {
  if (!sheetName.trim()) return { ok: false, error: "Thiếu tên bảng tính" };
  const ss = _findOrCreateSpreadsheet(sheetName, false);
  if (!ss) return { ok: false, error: "Không tìm thấy bảng tính: " + sheetName };
  const sheet = ss.getSheets()[0];
  const lastRow = sheet.getLastRow();
  const lastCol = Math.min(sheet.getLastColumn(), 10);
  if (lastRow === 0 || lastCol === 0) {
    return { ok: true, sheet_name: ss.getName(), rows: [] };
  }
  const n = Math.max(1, Math.min(10, rowsCount || 5));
  const startRow = Math.max(1, lastRow - n + 1);
  const data = sheet.getRange(startRow, 1, lastRow - startRow + 1, lastCol).getDisplayValues();
  return { ok: true, sheet_name: ss.getName(), total_rows: lastRow, rows: data };
}

function _findOrCreateDoc(name, createIfMissing) {
  const clean = name.trim();
  const files = DriveApp.searchFiles(
    "title = '" + _escapeQuery(clean) + "' and mimeType = '" + MimeType.GOOGLE_DOCS + "' and trashed = false"
  );
  if (files.hasNext()) {
    return DocumentApp.openById(files.next().getId());
  }
  const partial = DriveApp.searchFiles(
    "title contains '" + _escapeQuery(clean) + "' and mimeType = '" + MimeType.GOOGLE_DOCS + "' and trashed = false"
  );
  if (partial.hasNext()) {
    return DocumentApp.openById(partial.next().getId());
  }
  if (!createIfMissing) return null;
  return DocumentApp.create(clean);
}

function _docAppend(docName, text) {
  if (!docName.trim() || !text.trim()) {
    return { ok: false, error: "Thiếu tên tài liệu hoặc nội dung cần ghi" };
  }
  const doc = _findOrCreateDoc(docName, true);
  const now = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "dd/MM/yyyy HH:mm");
  doc.getBody().appendParagraph("[" + now + "] " + text.trim());
  doc.saveAndClose();
  return { ok: true, doc_name: doc.getName() };
}

function _docRead(docName, maxChars) {
  if (!docName.trim()) return { ok: false, error: "Thiếu tên tài liệu" };
  const doc = _findOrCreateDoc(docName, false);
  if (!doc) return { ok: false, error: "Không tìm thấy tài liệu: " + docName };
  const full = doc.getBody().getText().trim();
  const cap = Math.max(100, Math.min(1500, maxChars || 800));
  const excerpt = full.length > cap ? full.slice(0, cap) + "..." : full;
  return { ok: true, doc_name: doc.getName(), text: excerpt };
}
