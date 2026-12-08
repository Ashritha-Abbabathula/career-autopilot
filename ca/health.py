"""Say once, in plain words, when something stops working; and answer 'status'."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Optional

from . import backup, clock as clk, db

# what to do about each thing, and how many failures in a row before speaking up (one network blip is not news)
FAULTS = {
    "mail": (3, "I can't read your Gmail. Check the internet; if it carries on, make a new Gmail app password."),
    "sheet": (3, "Your Google Sheet is not accepting updates. In the Sheet: Extensions, Apps Script, Deploy again."),
    "schedule": (3, "I can't read your Schedule sheet. In the Sheet: Extensions, Apps Script, Deploy again."),
    "scout": (1, "The scout has not run for 2 days. Keep the laptop on with the Claude app open."),
    "backup": (1, "I could not save today's backup. Check that the disk has space and OneDrive is running."),
}


def report(conn, name: str, ok: bool) -> Optional[str]:
    """Record a result. Returns the message to send, only the first time something is properly broken."""
    if ok:
        db.set_setting(conn, f"fault_{name}", "0")
        db.set_setting(conn, f"fault_told_{name}", "")
        return None
    count = int(db.get_setting(conn, f"fault_{name}", "0") or 0) + 1
    db.set_setting(conn, f"fault_{name}", str(count))
    needed, advice = FAULTS[name]
    if count < needed or db.get_setting(conn, f"fault_told_{name}", ""):
        return None
    db.set_setting(conn, f"fault_told_{name}", "yes")
    return f"⚠️ **Something needs you**\n{advice}"


def scout_day(private_dir) -> Optional[date]:
    path = Path(private_dir) / "tracker" / "DAILY_DIGEST.md"
    return datetime.fromtimestamp(path.stat().st_mtime).date() if private_dir and path.is_file() else None


def _broken(conn, name: str) -> bool:
    return int(db.get_setting(conn, f"fault_{name}", "0") or 0) > 0


def _when(conn, key: str, tz_name: str) -> str:
    raw = db.get_setting(conn, key, "")
    if not raw:
        return "not yet"
    return datetime.fromisoformat(raw).astimezone(clk.tzinfo_for(tz_name)).strftime("%d %b %H:%M")


def status_text(app, today: date) -> str:
    conn, lines = app.conn, []

    def line(good: bool, title: str, detail: str):
        lines.append(f"{len(lines) + 1}. {'✅' if good else '⚠️'} **{title}**: {detail}")

    if app.fetch_mail is None:
        line(False, "Gmail", "not connected yet")
    elif _broken(conn, "mail"):
        line(False, "Gmail", FAULTS["mail"][1])
    else:
        line(True, "Gmail", f"last checked {_when(conn, 'last_mail_check', app.tz_name)}")
    if not app.sheet_url:
        line(False, "Google Sheet", "not connected yet")
    elif _broken(conn, "sheet"):
        line(False, "Google Sheet", FAULTS["sheet"][1])
    else:
        line(True, "Google Sheet", "up to date")
    if app.schedule_url:
        if _broken(conn, "schedule") or db.get_setting(conn, "schedule_failed", "") == "1":
            line(False, "Schedule sheet", FAULTS["schedule"][1])
        else:
            line(db.get_setting(conn, "plan_origin") == "sheet", "Schedule sheet",
                 "in step" if db.get_setting(conn, "plan_origin") == "sheet" else "not read yet")
    seen = scout_day(app.private_dir)
    if seen is None:
        line(False, "Scout", "has not run yet")
    else:
        line((today - seen).days < 2, "Scout", f"last ran {seen.strftime('%d %b')}")
    copies = backup.listing(app.private_dir) if app.private_dir else []
    if copies:
        line((today - backup.day_of(copies[0])).days < 2, "Backup", f"last saved {backup.day_of(copies[0]).strftime('%d %b')}")
    else:
        line(False, "Backup", "none yet. Send `backup`")
    if db.is_paused(conn):
        line(False, "Messages", "paused. Send `resume`")
    good = all("⚠️" not in x for x in lines)
    return ("💚 **All good**" if good else "🩺 **Mostly fine, one thing or more needs you**") + "\n" + "\n".join(lines)
