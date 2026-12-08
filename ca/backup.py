"""Daily copies of the bot's database (and the tracker CSV) in <private folder>/backups.

The private folder is inside OneDrive on the laptop, so a copy also leaves the machine. The database holds no
keys or passwords: those live only in .env, which is never copied.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

from . import db

KEEP_DAYS, KEEP_WEEKS, KEEP_SAFETY = 14, 8, 3
SAFETY = "before-restore"
_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{6})(?:_(" + SAFETY + r"))?\.sqlite$")
# where the bot is up to, not what the owner decided: a restore keeps today's values
_KEEP_SETTINGS = re.compile(r"^(tg_offset|last_.*)$")


def folder(private_dir) -> Path:
    return Path(private_dir) / "backups"


def listing(private_dir) -> List[Path]:
    """Newest first."""
    root = folder(private_dir)
    return sorted((p for p in root.glob("*.sqlite") if _NAME.match(p.name)), key=lambda p: p.name, reverse=True) \
        if root.is_dir() else []


def day_of(path: Path) -> date:
    return date.fromisoformat(_NAME.match(path.name).group(1))


def label(path: Path) -> str:
    m = _NAME.match(path.name)
    when = f"{day_of(path).strftime('%a %d %b')}, {m.group(2)[:2]}:{m.group(2)[2:4]}"
    note = " (saved just before a restore)" if m.group(3) else ""
    return f"{when} · {max(1, path.stat().st_size // 1024)} KB{note}"


def make(conn, private_dir, now_local: datetime, tracker_csv: Optional[Path] = None, safety: bool = False) -> Path:
    root = folder(private_dir)
    root.mkdir(parents=True, exist_ok=True)
    stem = now_local.strftime("%Y-%m-%d_%H%M%S") + (f"_{SAFETY}" if safety else "")
    target, part = root / f"{stem}.sqlite", root / f"{stem}.part"
    copy = sqlite3.connect(part)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    part.replace(target)                                  # a half-written copy never looks like a backup
    if tracker_csv and Path(tracker_csv).is_file():
        shutil.copyfile(tracker_csv, root / f"{stem}-applications.csv")
    prune(private_dir)
    return target


def prune(private_dir) -> None:
    """Keep the newest copy of each of the last 14 days and of 8 weeks, plus a few pre-restore copies."""
    keep, days, weeks, safety = set(), [], [], 0
    for p in listing(private_dir):
        if _NAME.match(p.name).group(3):
            safety += 1
            if safety <= KEEP_SAFETY:
                keep.add(p)
            continue
        d = day_of(p)
        week = d.isocalendar()[:2]
        if d not in days:
            days.append(d)
            if len(days) <= KEEP_DAYS:
                keep.add(p)
        if week not in weeks:
            weeks.append(week)
            if len(weeks) <= KEEP_WEEKS:
                keep.add(p)
    for p in listing(private_dir):
        if p not in keep:
            p.unlink(missing_ok=True)
            p.with_name(p.stem + "-applications.csv").unlink(missing_ok=True)


def made_today(private_dir, today: date) -> bool:
    return any(day_of(p) == today and not _NAME.match(p.name).group(3) for p in listing(private_dir))


def restore(conn, path: Path) -> None:
    """Replace everything in the live database with the copy. Raises ValueError for a damaged copy."""
    source = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        try:
            ok = source.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            source.execute("SELECT COUNT(*) FROM tasks")
        except sqlite3.DatabaseError:
            ok = False
        if not ok:
            raise ValueError("that copy is damaged")
        keep = [(r[0], r[1]) for r in conn.execute("SELECT key, value FROM settings") if _KEEP_SETTINGS.match(r[0])]
        conn.commit()
        source.backup(conn)
    finally:
        source.close()
    db.init_schema(conn)
    conn.execute("UPDATE outbox SET status = 'failed', error = 'restored' WHERE status = 'queued'")   # never resend
    for key, value in keep:
        db.set_setting(conn, key, value)
    db.set_setting(conn, "sheet_mark", "")                # send the restored tracker to the Sheet again
    conn.commit()
