"""The study plan lives in a Google Sheet: the bot reads it from there and writes its ticks and moves back.

A small Apps Script in that Sheet (docs/schedule_script.gs) answers two requests: read the Tasks tab, and
change rows in it. Its web address is a secret, because whoever has it can read and tick the plan.

Both sides can change things, so the bot remembers what it last saw in the Sheet for every row:
the Sheet differs from that memory -> the owner edited the Sheet, and the Sheet wins;
otherwise the bot differs from it  -> the bot changed something, and it is written to the Sheet.
Offline, nothing is lost: the difference is still there next time.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from typing import Optional

from . import db

KINDS = {"dsa": "dsa", "gate": "gate", "youtube": "youtube", "college": "college", "misc": "misc"}
PREFIX = {"dsa": "LeetCode ", "gate": "GATE ", "college": "College: "}


def active(url: str) -> bool:
    return str(url or "").startswith("https://script.google.com/")


def refresh(app, now: datetime, max_age: int = 30) -> bool:
    """Bring bot and Sheet into step, at most every max_age seconds. True when they are in step."""
    url = getattr(app, "schedule_url", "")
    if not active(url) or app.http is None:
        return False
    last = db.get_setting(app.conn, "schedule_try", "")
    if max_age and last and 0 <= (now - datetime.fromisoformat(last)).total_seconds() < max_age:
        return False
    db.set_setting(app.conn, "schedule_try", now.isoformat())
    return sync(app.conn, app.http, url, now)


def _call(conn, http, url: str, body: dict) -> Optional[dict]:
    status, text = http.request("POST", url, body=body, timeout=40)
    try:
        data = json.loads(text) if status == 200 else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or not data.get("ok"):
        db.set_setting(conn, "schedule_failed", "1" if status else "0")       # status 0 is offline, not refused
        return None
    db.set_setting(conn, "schedule_failed", "0")
    return data


def _slug(title: str) -> str:
    text = re.sub(r"[^a-z0-9 -]", "", re.sub(r"^\d+\.\s*", "", title).lower())
    return re.sub(r"[ -]+", "-", text).strip("-")


def _details(row: dict, kind: str, videos: dict) -> dict:
    meta = {"key": row["key"]}
    if kind == "dsa":
        meta["link"] = f"https://leetcode.com/problems/{_slug(row['title'])}/"
    elif kind == "youtube":
        name = re.split(r"[:(]", row["title"])[0].strip()
        if videos.get(name):
            meta["links"] = [[name, videos[name]]]
    elif row.get("info"):
        meta["detail"] = f"{row['info']} min of video" if kind == "gate" else str(row["info"])
    return meta


def _minutes(row: dict, kind: str) -> int:
    if kind == "gate":
        return int(row["info"]) if str(row.get("info", "")).isdigit() else 60
    return {"dsa": 40, "youtube": 120, "college": 30}.get(kind, 0)


def _valid(row) -> bool:
    try:
        date.fromisoformat(row["date"])
    except (KeyError, TypeError, ValueError):
        return False
    return bool(row.get("key")) and bool(str(row.get("title", "")).strip())


def sync(conn, http, url: str, now: Optional[datetime] = None) -> bool:
    data = _call(conn, http, url, {"action": "read"})
    if data is None:
        return False
    rows = [r for r in data.get("rows", []) if _valid(r)]
    tasks = [r for r in rows if str(r.get("type", "")).lower() != "event"]
    first = db.get_setting(conn, "plan_origin") != "sheet"
    known = {}
    if not first:
        for t in conn.execute("SELECT * FROM tasks WHERE source = 'plan'").fetchall():
            known[json.loads(t["meta"] or "{}").get("key", "")] = t
    keys = {r["key"] for r in tasks}
    gone = [k for k in known if k not in keys]
    if not tasks or len(gone) > max(20, len(known) // 2):          # a broken or emptied tab must not wipe the plan
        print("warning: the Schedule sheet looks empty or cut short, so nothing was changed")
        db.set_setting(conn, "schedule_failed", "1")
        return False
    if first:
        conn.execute("DELETE FROM tasks WHERE source = 'plan'")
    for key in gone:
        conn.execute("DELETE FROM tasks WHERE id = ?", (known[key]["id"],))
    seen = {} if first else json.loads(db.get_setting(conn, "schedule_seen", "") or "{}")
    created = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    videos = data.get("videos") or {}
    changes = []                                                     # (what to write, memory to keep once written)
    for row in tasks:
        key, title = row["key"], str(row["title"]).strip()
        kind = KINDS.get(str(row.get("type", "")).lower(), "misc")
        there = {"done": bool(row.get("done")), "date": row["date"], "skipped": bool(row.get("skipped"))}
        old = known.get(key)
        before = seen.get(key) or there
        here = dict(there)
        if old is not None:
            here = {"done": old["status"] == "done", "date": old["planned_date"], "skipped": old["status"] == "skipped"}
        want, write = dict(there), {}
        for field in ("done", "date", "skipped"):
            if there[field] == before[field] and here[field] != before[field]:
                want[field] = write[field] = here[field]
        if want["done"]:
            if want["skipped"]:                                      # ticked after being skipped: it is done
                write["skipped"] = False
            want["skipped"] = False
        status = "done" if want["done"] else "skipped" if want["skipped"] else "todo"
        if old is not None and old["status"] == "moved":
            status = "moved"
        values = (PREFIX.get(kind, "") + title, kind, want["date"], _minutes(row, kind), status,
                  0 if kind == "college" else 1, json.dumps(_details(row, kind, videos), ensure_ascii=False))
        if old is None:
            conn.execute("INSERT INTO tasks (title, kind, planned_date, minutes, status, movable, meta, source, created_at) "
                         "VALUES (?,?,?,?,?,?,?,'plan',?)", values + (created,))
        else:
            conn.execute("UPDATE tasks SET title = ?, kind = ?, planned_date = ?, minutes = ?, status = ?, movable = ?, meta = ? "
                         "WHERE id = ?", values + (old["id"],))
        if write:
            changes.append((dict(write, key=key), want))
            seen[key] = there                                        # until the Sheet accepts it
        else:
            seen[key] = want
    conn.execute("DELETE FROM events WHERE source = 'plan'")
    for row in rows:
        if str(row.get("type", "")).lower() == "event":
            conn.execute("INSERT INTO events (title, date, fixed, source) VALUES (?,?,1,'plan')",
                         (str(row["title"]).strip(), row["date"]))
    conn.commit()
    db.set_setting(conn, "plan_origin", "sheet")
    db.set_setting(conn, "plan_imported", "1")
    db.set_setting(conn, "plan_schema", str(db.SCHEMA_VERSION))
    db.set_setting(conn, "schedule_link", str(data.get("url", "")))
    db.set_setting(conn, "schedule_seen", json.dumps({k: v for k, v in seen.items() if k in keys}))
    if not changes:
        return True
    if _call(conn, http, url, {"action": "write", "changes": [c for c, _ in changes]}) is None:
        return False
    seen.update({change["key"]: want for change, want in changes})
    db.set_setting(conn, "schedule_seen", json.dumps({k: v for k, v in seen.items() if k in keys}))
    return True


def link(conn) -> str:
    return db.get_setting(conn, "schedule_link", "")
