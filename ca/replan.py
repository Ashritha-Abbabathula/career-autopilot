"""Changing the plan by rule: done, skip, push to another day, and "I only have N hours".

Every change is written to plan_changes with the before and after state, so 'undo'
can put things back exactly. Fixed items (exam preparation) never move.
"""
from __future__ import annotations

import difflib
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

from . import journal, planner, uistate, ui

KIND_WORDS = {
    "leetcode": "dsa", "lc": "dsa", "dsa": "dsa", "problem": "dsa", "problems": "dsa",
    "gate": "gate", "youtube": "youtube", "yt": "youtube", "video": "youtube", "videos": "youtube",
    "college": "college",
}
STUDY_KINDS = ("dsa", "gate", "youtube")
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_IN_DAYS = re.compile(r"^in\s+(\d+)\s+days?$")


class ReplanError(Exception):
    """A refused change. The message is safe to show to the owner."""

    def __init__(self, message: str, buttons=None):
        super().__init__(message)
        self.buttons = buttons or []


def parse_day(text: str, today: date) -> Optional[date]:
    t = (text or "").strip().lower().rstrip(".")
    if t in ("today", "tonight"):
        return today
    if t in ("tomorrow", "tmrw", "tmr"):
        return today + timedelta(days=1)
    if t == "day after tomorrow":
        return today + timedelta(days=2)
    if t in ("weekend", "the weekend"):
        t = "saturday"
    m = _IN_DAYS.match(t)
    if m:
        return today + timedelta(days=int(m.group(1)))
    if t.startswith("next "):
        t = t[5:]
    for i, name in enumerate(WEEKDAYS):
        if t == name or (len(t) >= 3 and name.startswith(t)):
            ahead = (i - today.weekday()) % 7
            return today + timedelta(days=ahead or 7)
    try:
        return date.fromisoformat(t)
    except ValueError:
        return None


def find_tasks(conn, query: str, day: date) -> List:
    """Tasks still to do on `day` that the words point at: a kind word, 'all', a number, or part of a title."""
    q = (query or "").strip().lower()
    if q.startswith("id:"):
        return conn.execute("SELECT * FROM tasks WHERE id = ? AND status = 'todo'", (int(q[3:]),)).fetchall()
    todo = planner.tasks_on(conn, day, include_done=False)
    if q in ("all", "everything", "all of it"):
        return todo
    if q in KIND_WORDS:
        return [t for t in todo if t["kind"] == KIND_WORDS[q]]
    words = q.split()
    if len(words) == 2 and words[0] in KIND_WORDS and words[1].isdigit():      # "leetcode 49"
        q = words[1]
    if q.isdigit():
        hits = [t for t in todo if re.search(rf"\b{q}\b", t["title"])]
        if hits:
            return hits
    return [t for t in todo if q and q in t["title"].lower()]


def _snapshot(conn, ids) -> list:
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(f"SELECT id, planned_date, status FROM tasks WHERE id IN ({marks}) ORDER BY id", list(ids)).fetchall()
    return [dict(r) for r in rows]


def _apply(conn, kind: str, ids, now: Optional[datetime], **change) -> int:
    before = _snapshot(conn, ids)
    sets = ", ".join(f"{k} = ?" for k in change)
    for i in ids:
        conn.execute(f"UPDATE tasks SET {sets} WHERE id = ?", list(change.values()) + [i])
    after = _snapshot(conn, ids)
    ts = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    cur = conn.execute("INSERT INTO plan_changes (ts, kind, before_json, after_json) VALUES (?,?,?,?)",
                       (ts, kind, json.dumps(before), json.dumps(after)))
    conn.commit()
    return cur.lastrowid


def _from_earlier(conn, query: str, day: date) -> List:
    """An unfinished task from a past day, named closely enough. Never 'all' or a whole kind at once."""
    q = (query or "").strip().lower()
    words = q.split()
    if len(words) == 2 and words[0] in KIND_WORDS and words[1].isdigit():
        q = words[1]
    if not q or q.startswith("id:") or q in KIND_WORDS or q in ("all", "everything", "all of it"):
        return []
    rows = conn.execute("SELECT * FROM tasks WHERE status = 'todo' AND planned_date < ? ORDER BY planned_date DESC, id",
                        (day.isoformat(),)).fetchall()
    pattern = rf"\b{q}\b" if q.isdigit() else re.escape(q)
    hits = [t for t in rows if re.search(pattern, t["title"].lower())]
    return hits[:1]


def _suggest(conn, query: str, day: date):
    """The word the owner probably meant, or None."""
    todo = planner.tasks_on(conn, day, include_done=False)
    kinds = [w for w, k in KIND_WORDS.items() if any(t["kind"] == k for t in todo) and len(w) > 2]
    words = {w.strip(".,:()").lower() for t in todo for w in t["title"].split() if len(w) > 3}
    hit = difflib.get_close_matches(query.lower(), kinds + sorted(words), n=1, cutoff=0.7)
    return hit[0] if hit else None


def _need(conn, query: str, day: date) -> List:
    rows = find_tasks(conn, query, day) or _from_earlier(conn, query, day)
    if not rows and query.startswith("id:"):
        raise ReplanError("👌 That one is already ticked or dropped.")
    if not rows:
        guess = _suggest(conn, query, day)
        if guess:
            raise ReplanError(f"🤔 Hmm, I don't see \"{ui.clean(query)}\". Did you mean **{ui.clean(guess)}**?",
                              [[(f"Yes, tick {guess}"[:40], f"#done {guess}"), ("📋 Show my list", "today")]])
        raise ReplanError(f"🤔 I don't see \"{ui.clean(query)}\" on your list. Send `today` to look.",
                          [[("📋 Show my list", "today")]])
    return rows


def _names(rows, limit: int = 4) -> str:
    names = [ui.clean(r["title"]) for r in rows[:limit]]
    if len(rows) > limit:
        names.append(f"and {len(rows) - limit} more")
    return "; ".join(names)


def done(conn, query: str, today: date, now: Optional[datetime] = None) -> str:
    rows = _need(conn, query, today)
    _apply(conn, "done", [r["id"] for r in rows], now, status="done")
    uistate.mirror_tasks_to_state(conn, [r["id"] for r in rows])      # the calendar page shows it ticked too
    left = planner.study_minutes(conn, today)
    tail = f"\nStudy time left today: {planner._fmt_minutes(left)}." if left else "\nThat is everything for today 🎉"
    return f"✅ Ticked: {_names(rows)}" + tail


def skip(conn, query: str, today: date, now: Optional[datetime] = None) -> str:
    rows = _need(conn, query, today)
    _apply(conn, "skip", [r["id"] for r in rows], now, status="skipped")
    return f"➖ Skipped: {_names(rows)}"


def push(conn, query: str, to_text: str, today: date, now: Optional[datetime] = None) -> str:
    target = parse_day(to_text, today)
    if target is None:
        raise ReplanError(f"Which day is \"{ui.clean(to_text)}\"? Try `tomorrow`, `saturday` or a date like 2026-12-01.")
    if target <= today:
        raise ReplanError("I can only move things to a later day.")
    rows = _need(conn, query, today)
    fixed = [r for r in rows if not r["movable"]]
    movable = [r for r in rows if r["movable"]]
    if not movable:
        raise ReplanError(f"📌 {_names(fixed)} is fixed and cannot move.")
    _apply(conn, "push", [r["id"] for r in movable], now, planned_date=target.isoformat())
    load = planner.study_minutes(conn, target)
    msg = f"➡️ Moved to {target.strftime('%a %d %b')}: {_names(movable)}\nThat day now has {planner._fmt_minutes(load)} of study."
    if fixed:
        msg += f"\nLeft in place (fixed): {_names(fixed)}"
    return msg


def free_hours(conn, hours: float, today: date, now: Optional[datetime] = None) -> str:
    """Keep what fits in the hours she has, in priority order, and move the rest to tomorrow."""
    budget = int(hours * 60)
    todo = [t for t in planner.tasks_on(conn, today, include_done=False) if t["kind"] in STUDY_KINDS and t["movable"]]
    if not todo:
        return "There is no study left to fit in today."
    keep, move, used = [], [], 0
    for t in todo:
        if used + t["minutes"] <= budget:
            keep.append(t)
            used += t["minutes"]
        else:
            move.append(t)
    if not move:
        return f"Everything left fits: {planner._fmt_minutes(used)} of study for your {hours:g} hours."
    tomorrow = today + timedelta(days=1)
    _apply(conn, "free_hours", [t["id"] for t in move], now, planned_date=tomorrow.isoformat())
    lines = [f"For {hours:g} hours I kept {planner._fmt_minutes(used)}:" if keep else f"Nothing fits in {hours:g} hours, so today is clear."]
    lines += [f"{n}. {ui.clean(t['title'])}" for n, t in enumerate(keep, 1)]
    lines.append(f"Moved to tomorrow: {_names(move)}.")
    lines.append(f"Tomorrow now has {planner._fmt_minutes(planner.study_minutes(conn, tomorrow))} of study.")
    return "\n".join(lines)


def last_change(conn):
    return conn.execute("SELECT * FROM plan_changes WHERE undone = 0 ORDER BY id DESC LIMIT 1").fetchone()


def undo_last(conn) -> Optional[str]:
    row = last_change(conn)
    if row is None:
        return None
    what = journal.label(row)
    if row["kind"] == "journal":
        journal.undo(conn, row)
    else:
        before = json.loads(row["before_json"])
        for item in before:
            conn.execute("UPDATE tasks SET planned_date = ?, status = ? WHERE id = ?",
                         (item["planned_date"], item["status"], item["id"]))
        conn.execute("UPDATE plan_changes SET undone = 1 WHERE id = ?", (row["id"],))
        conn.commit()
        uistate.mirror_tasks_to_state(conn, [item["id"] for item in before])
    return f"↩️ Undone. I took back: {what}"

