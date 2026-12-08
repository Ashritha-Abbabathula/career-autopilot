"""Remember what a change looked like before, so that 'undo' can put anything back.

A change is wrapped in `with journal.recorded(conn, now):`. The tables are compared before and after, and the
rows that differ are written to plan_changes. A tracker row that was added is not deleted on undo (the Sheet
and the shared CSV would keep or bring back a ghost): it is marked removed.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import List, Optional

from . import uistate

TABLES = ("tasks", "applications", "approvals", "reminders")


def _read(conn) -> dict:
    return {t: {r["id"]: dict(r) for r in conn.execute(f"SELECT * FROM {t}")} for t in TABLES}


def _title(table: str, row: dict) -> str:
    key = {"tasks": "title", "applications": "organisation", "approvals": "summary", "reminders": "text"}[table]
    return " ".join(str(row.get(key, "")).replace("**", "").replace("`", "'").split())[:60]


def describe(before: dict, added: dict, after: dict) -> str:
    """Plain words for what happened, used by 'undo' and 'history'."""
    notes = []
    for table, rows in before.items():
        for row_id, old in rows.items():
            new = after[table].get(int(row_id), old)
            name = _title(table, new)
            if table == "tasks":
                if old["planned_date"] != new["planned_date"]:
                    notes.append(f"moved {name}")
                else:
                    notes.append({"done": f"ticked {name}", "skipped": f"skipped {name}"}.get(new["status"], f"changed {name}"))
            elif table == "applications":
                if old["status"] != new["status"]:
                    notes.append(f"marked {name} as {new['status']}")
                else:
                    notes.append(f"updated {name}")
            elif table == "approvals":
                notes.append({"approved": f"closed the draft '{name}'", "rejected": f"dropped the draft '{name}'"}
                             .get(new["status"], f"changed the draft '{name}'"))
    for table, ids in added.items():
        for row_id in ids:
            notes.append(f"added {_title(table, after[table][row_id])}")
    # the tracker change says more than the task that follows it
    notes.sort(key=lambda n: (not n.startswith(("marked", "added", "closed", "dropped")), ))
    more = f" and {len(notes) - 2} more" if len(notes) > 2 else ""
    return ", ".join(notes[:2]) + more


@contextmanager
def recorded(conn, now: Optional[datetime] = None):
    """Everything changed inside becomes one entry that a single 'undo' reverses."""
    start = conn.execute("SELECT COALESCE(MAX(id), 0) FROM plan_changes").fetchone()[0]
    old = _read(conn)
    try:
        yield
    finally:
        new = _read(conn)
        before = {t: {str(i): row for i, row in old[t].items() if new[t].get(i) != row} for t in TABLES}
        added = {t: sorted(set(new[t]) - set(old[t])) for t in TABLES}
        before = {t: v for t, v in before.items() if v}
        added = {t: v for t, v in added.items() if v}
        if before or added:
            conn.execute("DELETE FROM plan_changes WHERE id > ?", (start,))       # this entry covers them
            ts = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
            conn.execute("INSERT INTO plan_changes (ts, kind, before_json, after_json) VALUES (?,?,?,?)",
                         (ts, "journal", json.dumps({"rows": before, "added": added}),
                          json.dumps({"label": describe(before, added, new)})))
            conn.commit()


def label(change) -> str:
    if change["kind"] == "journal":
        return json.loads(change["after_json"]).get("label", "a change")
    return {"done": "ticked a task", "skip": "skipped a task", "push": "moved a task",
            "free_hours": "refitted your day"}.get(change["kind"], "a change")


def undo(conn, change) -> bool:
    """Reverse one entry. True when the tracker was touched."""
    data = json.loads(change["before_json"])
    for table, rows in data["rows"].items():
        for row in rows.values():
            columns = [c for c in row if c != "id"]
            sets = ", ".join(f"{c} = ?" for c in columns)
            conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [row[c] for c in columns] + [row["id"]])
    for table, ids in data["added"].items():
        for row_id in ids:
            if table == "applications":
                conn.execute("UPDATE applications SET status = 'removed', decision = 'SKIP', next_action = '', "
                             "next_action_date = '' WHERE id = ?", (row_id,))
            elif table == "approvals":
                conn.execute("UPDATE approvals SET status = 'rejected' WHERE id = ?", (row_id,))
            else:
                conn.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
    conn.execute("UPDATE plan_changes SET undone = 1 WHERE id = ?", (change["id"],))
    conn.commit()
    tasks = [int(i) for i in data["rows"].get("tasks", {})]
    if tasks:
        uistate.mirror_tasks_to_state(conn, tasks)
    return "applications" in data["rows"] or "applications" in data["added"]


def recent(conn, limit: int = 5) -> List:
    return conn.execute("SELECT * FROM plan_changes WHERE undone = 0 ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
