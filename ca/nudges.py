"""Reminder texts for the daily jobs. Honest by design: it reports what it could read and what it could not."""
from __future__ import annotations

from datetime import date
from typing import Optional

from . import planner, ui


def streak_hint(conn, today: date, lc, gh) -> Optional[str]:
    """A reminder when no LeetCode problem is done yet today, naming real work; None when all is well.
    It never suggests faking activity: the suggestion is today's planned problem."""
    if lc is not None and lc.solved_today > 0:
        return None
    plan = [t for t in planner.tasks_on(conn, today, include_done=False) if t["kind"] == "dsa"]
    if lc is None:
        parts = ["🔥 I could not check LeetCode just now, so check it yourself."]
    else:
        parts = [f"🔥 No LeetCode problem yet today (streak {lc.streak})."]
    parts.append(f"Today's one: {ui.clean(plan[0]['title'])}" if plan else "Pick any problem you have been meaning to redo.")
    if gh is not None and gh.commits_today == 0:
        parts.append("Nothing pushed to GitHub today either. Push only work that is real.")
    return "\n".join(parts)


def night_check(conn, today: date, lc, gh, sheet: str = "") -> str:
    """The nightly message: what is left, LeetCode, GitHub and the tracker."""
    lines = [checkin(conn, today), ""]
    if lc is None:
        lines.append("🧩 LeetCode: I could not check it just now.")
    else:
        lines.append(f"🧩 LeetCode: {'done today ✅' if lc.solved_today else 'nothing yet today'} (streak {lc.streak})")
    if gh is None:
        lines.append("🐙 GitHub: I could not check it just now.")
    else:
        lines.append(f"🐙 GitHub: {gh.commits_today} pushed today ✅" if gh.commits_today else "🐙 GitHub: nothing pushed today")
    if sheet:
        lines += ["", f"📊 Your applications:\n{sheet}"]
    return "\n".join(lines)


def checkin(conn, today: date) -> str:
    todo = planner.tasks_on(conn, today, include_done=False)
    if not todo:
        return "🌙 **Evening check-in**\nEverything planned for today is done. Rest well."
    left = planner.study_minutes(conn, today)
    lines = [f"🌙 **Evening check-in**",
             f"{len(todo)} thing{'s' if len(todo) != 1 else ''} not done yet ({planner._fmt_minutes(left)})", ""]
    lines += [f"{n}. {ui.clean(t['title'])}" for n, t in enumerate(todo[:10], 1)]
    if len(todo) > 10:
        lines.append(f"...and {len(todo) - 10} more (`today` shows all)")
    return "\n".join(lines)


def checkin_buttons(conn, today: date) -> list:
    todo = planner.tasks_on(conn, today, include_done=False)[:10]
    if not todo:
        return []
    ticks = ui.tick_buttons([(n, t["id"]) for n, t in enumerate(todo, 1)], f"day {today.isoformat()}")
    return ticks + [[("➡️ Move the rest to tomorrow", f"#pushall {today.isoformat()}")]]
