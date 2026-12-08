"""Keep the owner's Google Sheet in step with the tracker.

A small Apps Script (docs/sheet_script.gs) that she adds to her own Sheet receives the rows. Its web address
is a secret: anyone who has it can write to that tab. Without it, the Sheet is left to the daily scout.
"""
from __future__ import annotations

import hashlib
import json

from . import db, tracker


def push(conn, http, url: str) -> bool:
    """Send every row when something changed since the last good send. True when the Sheet was updated."""
    if not url.startswith("https://script.google.com/"):
        return False
    rows = [[str(r[k] if r[k] is not None else "") for k in tracker.CSV_HEADER] for r in tracker.list_apps(conn)]
    mark = hashlib.sha256(json.dumps([url, rows]).encode()).hexdigest()
    db.set_setting(conn, "sheet_failed", "0")
    if db.get_setting(conn, "sheet_mark", "") == mark:
        return False
    status, text = http.request("POST", url, body={"header": tracker.CSV_HEADER, "rows": rows}, timeout=40)
    refused = bool(status) and (status != 200 or text.strip() != "ok")      # status 0 means offline, not refused
    db.set_setting(conn, "sheet_failed", "1" if refused else "0")
    if status != 200 or text.strip() != "ok":
        print("warning: the Google Sheet did not accept the update")
        return False
    db.set_setting(conn, "sheet_mark", mark)
    return True
