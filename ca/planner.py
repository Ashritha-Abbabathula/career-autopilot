"""The study plan: load it into the database, and say what a day or a week looks like.

The plan itself (problem lists, lectures, exam dates) is the owner's private data and is
read from her private folder. This file only knows the shape:

plan     = {"dsa": [{"id", "title"}], "youtube": [{"title", "links"}],
            "gate_days": [{"minutes", "items": [{"subject", "title", "video_min"}]}]}
settings = {"start", "end", "gate_start", "progress": {"dsa_done", "youtube_done", "gate_done"},
            "dsa_per_day_before_gate", "dsa_per_day_after_gate",
            "exams": {"YYYY-MM-DD": "name"}, "prep": {"YYYY-MM-DD": "what"},
            "items": [{"date", "kind", "title"}]}
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from . import approvals, db, deadlines, ui

MINUTES = {"dsa": 30, "youtube": 120, "gate": 60}
ORDER = {"college": 0, "dsa": 1, "gate": 2, "youtube": 3, "misc": 3.5, "touch": 4, "ok": 5, "info": 6}
LABEL = {"college": "College", "dsa": "LeetCode", "gate": "GATE", "youtube": "YouTube", "misc": "Misc",
         "touch": "Only you can do", "ok": "Needs your yes", "info": "Good to know"}
EXAM_WORDS = ("fat", "exam", "test")


def _days(a: date, b: date):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def _add_task(conn, title, kind, day: date, minutes=0, movable=1, source="plan", meta=None):
    conn.execute(
        "INSERT INTO tasks (title, kind, planned_date, minutes, movable, source, created_at, meta) VALUES (?,?,?,?,?,?,?,?)",
        (title, kind, day.isoformat(), minutes, movable, source, datetime.now(timezone.utc).isoformat(timespec="seconds"),
         json.dumps(meta, ensure_ascii=False) if meta else ""))


def import_plan(conn, plan: dict, settings: dict, force: bool = False) -> dict:
    """Lay the plan onto dates. Refuses to run twice unless force=True, which rebuilds
    only what is still to do and keeps everything already done."""
    if db.get_setting(conn, "plan_imported") == "1" and not force:
        raise ValueError("the plan is already imported; use force=True to rebuild what is left")
    done = {k: conn.execute("SELECT COUNT(*) FROM tasks WHERE source='plan' AND kind=? AND status='done'", (k,)).fetchone()[0]
            for k in ("dsa", "youtube")}
    gate_days_done = conn.execute(
        "SELECT COUNT(DISTINCT planned_date) FROM tasks WHERE source='plan' AND kind='gate' AND status='done'").fetchone()[0]
    conn.execute("DELETE FROM tasks WHERE source IN ('plan','plan_item') AND status = 'todo'")
    conn.execute("DELETE FROM events WHERE source = 'plan'")

    start, end = date.fromisoformat(settings["start"]), date.fromisoformat(settings["end"])
    gate_start = date.fromisoformat(settings.get("gate_start", settings["start"]))
    progress = settings.get("progress", {})
    counts = {"dsa": 0, "youtube": 0, "gate": 0, "exams": 0, "items": 0}

    for day, name in settings.get("exams", {}).items():
        conn.execute("INSERT INTO events (title, date, fixed, source) VALUES (?,?,1,'plan')", (name, day))
        counts["exams"] += 1
    for day, what in settings.get("prep", {}).items():
        d = date.fromisoformat(day)
        if start <= d <= end:
            _add_task(conn, what, "college", d, movable=0, meta={"detail": "Your own college study."})

    dsa = plan.get("dsa", [])[progress.get("dsa_done", 0) + done["dsa"]:]
    before, after = settings.get("dsa_per_day_before_gate", 1), settings.get("dsa_per_day_after_gate", 3)
    i = 0
    for d in _days(start, end):
        for _ in range(before if d < gate_start else after):
            if i >= len(dsa):
                break
            p = dsa[i]
            i += 1
            _add_task(conn, f"LeetCode {p['id']}: {p['title']}", "dsa", d, MINUTES["dsa"],
                      meta={"link": "https://leetcode.com/problemset/?search=" + str(p["id"])})
            counts["dsa"] += 1

    yts = plan.get("youtube", [])[progress.get("youtube_done", 0) + done["youtube"]:]
    for d, y in zip(_days(max(gate_start, start), end), yts):
        _add_task(conn, y["title"], "youtube", d, MINUTES["youtube"], meta={"links": y.get("links", [])})
        counts["youtube"] += 1

    gdays = plan.get("gate_days", [])[progress.get("gate_done", 0) + gate_days_done:]
    for d, g in zip(_days(max(gate_start, start), end), gdays):
        for it in g.get("items", []):
            _add_task(conn, f"GATE {it['subject']}: {it['title']}", "gate", d, it.get("video_min") or MINUTES["gate"],
                      meta={"detail": f"{it['video_min']} min of video" if it.get("video_min") else "Practice and revision"})
            counts["gate"] += 1

    for it in settings.get("items", []):
        d = date.fromisoformat(it["date"])
        if start <= d <= end:
            _add_task(conn, it["title"], it.get("kind", "info"), d, movable=1, source="plan_item",
                      meta={"detail": it["detail"]} if it.get("detail") else None)
            counts["items"] += 1

    conn.commit()
    db.set_setting(conn, "plan_imported", "1")
    db.set_setting(conn, "plan_info", json.dumps({
        "start": settings["start"], "end": settings["end"],
        "base": {"dsa": progress.get("dsa_done", 0), "youtube": progress.get("youtube_done", 0), "gate": progress.get("gate_done", 0)},
        "totals": {"dsa": len(plan.get("dsa", [])), "youtube": len(plan.get("youtube", [])), "gate": len(plan.get("gate_days", []))}}))
    db.set_setting(conn, "plan_schema", str(db.SCHEMA_VERSION))
    return counts


def import_from_files(conn, plan_path, settings_path, force: bool = False) -> dict:
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    return import_plan(conn, plan, settings, force=force)


# ---- reading the plan ----------------------------------------------------
def left_over(conn, today: date) -> List:
    """Unfinished tasks from past days, newest first. They stay on their day until done or skipped."""
    return conn.execute("SELECT * FROM tasks WHERE status = 'todo' AND planned_date < ? ORDER BY planned_date DESC, id",
                        (today.isoformat(),)).fetchall()


def task_line(number: int, row, with_date: bool = False) -> str:
    when = f"{date.fromisoformat(row['planned_date']).strftime('%d %b')}: " if with_date else ""
    return f"{number}. {_mark(row)}{when}{ui.clean(row['title'])}"


def left_over_text(conn, today: date, limit: int = ui.PAGE, offset: int = 0) -> str:
    rows = left_over(conn, today)
    if not rows:
        return "🎉 Nothing is left over from earlier days."
    kinds = {}
    for r in rows:
        name = {"dsa": "LeetCode", "gate": "GATE", "youtube": "YouTube", "college": "college"}.get(r["kind"], "other")
        kinds[name] = kinds.get(name, 0) + 1
    lines = [f"⏳ **{len(rows)} still pending from earlier days**",
             ", ".join(f"{n} {k}" for k, n in kinds.items()) + ". Newest first.", ""]
    lines += [task_line(offset + i + 1, r, with_date=True) for i, r in enumerate(rows[offset:offset + limit])]
    lines += ["", "Tap ✅ or type `done 1`. Too much? `start fresh` clears the backlog."]
    return "\n".join(lines)


def open_tasks(conn) -> List:
    """Everything still to do, oldest day first."""
    rows = conn.execute("SELECT * FROM tasks WHERE status = 'todo' AND planned_date IS NOT NULL").fetchall()
    return sorted(rows, key=lambda r: (r["planned_date"], ORDER.get(r["kind"], 9), r["id"]))


def all_tasks_text(conn, offset: int = 0, limit: int = ui.PAGE) -> str:
    rows = open_tasks(conn)
    if not rows:
        return "🎉 Nothing is open."
    lines, day = [f"🗂 **{len(rows)} open tasks, by date**"], None
    for i, r in enumerate(rows[offset:offset + limit]):
        if r["planned_date"] != day:
            day = r["planned_date"]
            lines += ["", f"**{date.fromisoformat(day).strftime('%a %d %b')}**"]
        lines.append(task_line(offset + i + 1, r))
    return "\n".join(lines)


def tasks_on(conn, day: date, include_done: bool = True) -> List:
    sql = "SELECT * FROM tasks WHERE planned_date = ? AND status != 'moved'"
    if not include_done:
        sql += " AND status = 'todo'"
    rows = conn.execute(sql + " ORDER BY id", (day.isoformat(),)).fetchall()
    return sorted(rows, key=lambda r: (ORDER.get(r["kind"], 9), r["id"]))


def events_on(conn, day: date) -> List:
    return conn.execute("SELECT * FROM events WHERE date = ? ORDER BY start_time, id", (day.isoformat(),)).fetchall()


def is_exam(title: str) -> bool:
    words = title.lower().replace(",", " ").split()
    return any(w in EXAM_WORDS for w in words)


def study_minutes(conn, day: date) -> int:
    return sum(r["minutes"] for r in tasks_on(conn, day) if r["status"] == "todo")


def _fmt_minutes(m: int) -> str:
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else f"{m}m"


def _mark(row) -> str:
    return {"done": "✅ ", "skipped": "➖ "}.get(row["status"], "⬜ ")


def day_text(conn, day: date, today: Optional[date] = None) -> str:
    today = today or day
    head = "Today" if day == today else "Tomorrow" if day == today + timedelta(days=1) else day.strftime("%A")
    lines = [f"📋 **{head}, {day.strftime('%a %d %b')}**"]
    events = events_on(conn, day)
    for e in events:
        lines.append(f"📝 EXAM: {ui.clean(e['title'])}" if is_exam(e["title"]) else f"📌 {ui.clean(e['title'])}")
    tasks = tasks_on(conn, day)
    if not tasks and not events:
        lines.append("Nothing planned. A free day 🌿")
        return "\n".join(lines)
    kind = None
    for number, t in enumerate(tasks, 1):
        if t["kind"] != kind:
            kind = t["kind"]
            lines += ["", f"**{LABEL.get(kind, kind.title())}**"]
        lines.append(task_line(number, t))
    minutes = study_minutes(conn, day)
    if minutes:
        lines += ["", f"⏱ Study time left: {_fmt_minutes(minutes)}"]
    return "\n".join(lines)


def day_buttons(conn, day: date, view: str = "day") -> list:
    """A tick button for each thing still to do, numbered as in day_text."""
    todo = [(n, t["id"]) for n, t in enumerate(tasks_on(conn, day), 1) if t["status"] == "todo"]
    return ui.tick_buttons(todo, f"{view} {day.isoformat()}")


def morning_card(conn, today: date) -> str:
    lines = ["☀️ **Good morning!**"]
    exams = [e for e in events_on(conn, today) if is_exam(e["title"])]
    if exams:
        lines.append(f"Exam day: {ui.clean(exams[0]['title'])}. That is the only thing that matters today. All the best 🍀")
    lines += ["", day_text(conn, today)]
    due = [i for i in deadlines.upcoming(conn, today, days=7)]
    if due:
        lines += ["", "⏰ **Closing soon**"]
        lines += [f"{n}. {deadlines.label(i, today)}" for n, i in enumerate(due[:5], 1)]
    waiting = len(approvals.pending(conn))
    if waiting:
        lines += ["", f"💌 {waiting} thing{'s' if waiting != 1 else ''} waiting for you. Send `drafts`."]
    return "\n".join(lines)


def week_text(conn, today: date, days: int = 7) -> str:
    lines = ["🗓 **Your week**", ""]
    for number, d in enumerate(_days(today, today + timedelta(days=days - 1)), 1):
        tasks = tasks_on(conn, d)
        events = events_on(conn, d)
        bits = [("EXAM " if is_exam(e["title"]) else "") + ui.clean(e["title"]) for e in events]
        per_kind = {}
        for t in tasks:
            if t["status"] == "todo":
                per_kind[t["kind"]] = per_kind.get(t["kind"], 0) + 1
        for k in sorted(per_kind, key=lambda k: ORDER.get(k, 9)):
            if k == "college":
                bits += [ui.clean(t["title"]) for t in tasks if t["kind"] == "college" and t["status"] == "todo"]
            else:
                bits.append(f"{per_kind[k]} {LABEL.get(k, k)}")
        minutes = study_minutes(conn, d)
        tail = f" ({_fmt_minutes(minutes)})" if minutes else ""
        lines.append(f"{number}. **{d.strftime('%a %d %b')}**: " + ("; ".join(bits) if bits else "free") + tail)
    return "\n".join(lines)


# ---- the original 90-day plan ---------------------------------------------------
def _clean(text: str) -> str:
    return (text or "").replace("\ufffd", "-").strip()


def import_original(conn, sched: dict, items=None) -> dict:
    """Load the schedule exactly as the owner's original 90-day page lays it out (read from that page's own
    script): 60 LeetCode days, the YouTube list, 67 GATE days, college modules and the college events.
    Ticks are not stored here: they come from the page's state (see uistate), so the two always agree.
    items: the assistant's own dated items (needs-your-OK, only-you-can-do, dates to know)."""
    conn.execute("DELETE FROM tasks WHERE source = 'plan'")
    conn.execute("DELETE FROM tasks WHERE source = 'plan_item' AND status = 'todo'")
    conn.execute("DELETE FROM events WHERE source = 'plan'")
    counts = {"dsa": 0, "youtube": 0, "gate": 0, "college": 0, "events": 0, "items": 0}
    subjects = [name for _, name in sched.get("GS", [])]
    for day, titles in sched.get("EV", {}).items():
        for title in titles:
            conn.execute("INSERT INTO events (title, date, fixed, source) VALUES (?,?,1,'plan')", (_clean(title), day))
            counts["events"] += 1
    for day, q in sched.get("dp", {}).items():
        for pid, title in sched["DAYS"][q][1]:
            _add_task(conn, f"LeetCode {pid}: {_clean(title)}", "dsa", D(day), 40,
                      meta={"key": str(pid), "link": "https://leetcode.com/problemset/?search=" + str(pid)})
            counts["dsa"] += 1
    for day, p in sched.get("plan", {}).items():
        y = sched["YT"][p]
        _add_task(conn, _clean(y["t"]), "youtube", D(day), MINUTES["youtube"],
                  meta={"key": f"y{p}", "links": y.get("l", [])})
        counts["youtube"] += 1
    for day, g in sched.get("mp", {}).items():
        for j, (subject, title, video_min) in enumerate(sched["GD"][g]["it"]):
            label = subjects[subject] if subject < len(subjects) else "GATE"
            _add_task(conn, f"GATE {label}: {_clean(title)}", "gate", D(day), video_min or MINUTES["gate"],
                      meta={"key": f"g{g}-{j}", "detail": f"{video_min} min of video" if video_min else "Practice and revision"})
            counts["gate"] += 1
    col, order = sched.get("COL", []), sched.get("ORD", [])
    for day, modules in sched.get("cm", {}).items():
        for i in modules:
            course = col[order[i // 6]]
            _add_task(conn, f"College: {course[1]}, module {i % 6 + 1}", "college", D(day), 60 // max(1, len(modules)),
                      movable=0, meta={"key": f"c{i}", "detail": "Your own college study."})
            counts["college"] += 1
    for it in items or []:
        _add_task(conn, it["title"], it.get("kind", "info"), D(it["date"]), movable=1, source="plan_item",
                  meta={"detail": it["detail"]} if it.get("detail") else None)
        counts["items"] += 1
    conn.commit()
    db.set_setting(conn, "plan_imported", "1")
    db.set_setting(conn, "plan_schema", str(db.SCHEMA_VERSION))
    db.set_setting(conn, "plan_origin", "original")
    db.set_setting(conn, "plan_info", json.dumps({
        "start": _page_date(sched["START"]).isoformat(),
        "end": _page_date(sched["END"]).isoformat(), "base": {"dsa": 0, "youtube": 0, "gate": 0},
        "totals": {"dsa": sum(len(d[1]) for d in sched["DAYS"]), "youtube": len(sched["YT"]), "gate": len(sched["GD"])}}))
    from . import uistate
    uistate.sync_tasks_from_state(conn)
    return counts


def D(text: str) -> date:
    return date.fromisoformat(text)


def _page_date(iso: str) -> date:
    """The page's START and END come out of its script as UTC instants of local midnight (India, UTC+5:30)."""
    return (datetime.fromisoformat(iso.replace("Z", "+00:00")) + timedelta(hours=5, minutes=30)).date()
