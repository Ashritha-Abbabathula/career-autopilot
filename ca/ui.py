"""What the owner sees and taps: numbered lists, buttons and the help screen.

Text uses **bold** and `code`; the Telegram sender turns them into real formatting.
Buttons are rows of (label, command). A tap sends the command back, exactly as if it had been typed.
"""
from __future__ import annotations

import json
from typing import List, Optional

from . import db

PAGE = 10

# the row of buttons that stays under the chat
KEYBOARD = [["📋 Today", "⏳ Pending", "💌 Drafts"], ["📊 Sheet", "❓ Help"]]
KEYBOARD_WORDS = {"📋 Today": "today", "⏳ Pending": "pending", "💌 Drafts": "drafts", "📊 Sheet": "sheet", "❓ Help": "help"}

# Telegram's "/" menu
MENU = [("today", "My list for today"), ("pending", "What is left from earlier days"), ("drafts", "Mails and posts to check"),
        ("apps", "My applications"), ("sheet", "My Google Sheet"), ("undo", "Take back the last change"),
        ("backup", "Save a copy now"), ("status", "Is everything working?"), ("help", "Everything I can do")]

HELP_GROUPS = [
    ("📋 My day", [("today", "your list for today"), ("week", "the next 7 days"), ("pending", "what is left from earlier days"),
                   ("all tasks", "everything still open, by date"), ("friday", "any day's list"),
                   ("done 1", "tick item 1 (or `done leetcode`)"), ("skip 1", "drop it"),
                   ("push 1 to tomorrow", "move it"), ("3 hours", "fit today into the time you have"),
                   ("start fresh", "clear the old backlog")]),
    ("🎯 Applications", [("apps", "everything you are tracking"), ("add <link>", "I research it and track it"),
                         ("applied 1", "mark it as applied"), ("sheet", "your Google Sheet"),
                         ("digest", "what the scout found")]),
    ("💌 Mails", [("drafts", "mails and posts waiting for you"), ("show 1", "read one"), ("sent 1", "you sent it"),
                  ("mail ISRO", "write one for that application"), ("check mail", "look for replies now")]),
    ("↩️ Fix a mistake", [("undo", "take back the last change"), ("history", "the last changes I made"),
                          ("reopen 1", "a rejection I got wrong")]),
    ("💾 Backups", [("backup", "save a copy now"), ("backups", "the saved copies"), ("restore 1", "go back to a copy")]),
    ("⚙️ Settings", [("status", "is everything working?"), ("focus", "exam mode: only the important messages"),
                     ("pause", "stop messaging me"), ("resume", "start again"), ("calendar", "your calendar page"),
                     ("scorecard", "how the week went")]),
]


def help_text() -> str:
    lines, n = ["🌸 **Everything I can do**", "Tap a button below, or just type."], 0
    for title, items in HELP_GROUPS:
        lines += ["", f"**{title}**"]
        for command, what in items:
            n += 1
            lines.append(f"{n}. `{command}`: {what}")
    lines += ["", "📎 Paste any internship link or post and I will judge it."]
    return "\n".join(lines)


HELP_BUTTONS = [[("📋 My day", "today"), ("🎯 Applications", "apps"), ("💌 Mails", "drafts")],
                [("↩️ History", "history"), ("💾 Backups", "backups"), ("⚙️ Status", "status")]]


def clean(text: str) -> str:
    """Names from the web must not switch formatting on."""
    return (text or "").replace("**", "").replace("`", "'")


# ---- "item 2" means item 2 of the list last shown -------------------------
def remember(conn, kind: str, ids) -> None:
    db.set_setting(conn, "last_list", json.dumps({"kind": kind, "ids": list(ids)}))


def pick(conn, kind: str, number: int) -> Optional[object]:
    """The thing behind `number` if the last list shown was of this kind, else None."""
    try:
        last = json.loads(db.get_setting(conn, "last_list", "") or "{}")
    except ValueError:
        return None
    ids = last.get("ids") or []
    if last.get("kind") != kind or not 1 <= number <= len(ids):
        return None
    return ids[number - 1]


def last_kind(conn) -> str:
    try:
        return json.loads(db.get_setting(conn, "last_list", "") or "{}").get("kind", "")
    except ValueError:
        return ""


# ---- buttons ---------------------------------------------------------------
def rows(buttons: List[tuple], width: int = 4) -> list:
    return [buttons[i:i + width] for i in range(0, len(buttons), width)]


def tick_buttons(numbered, view: str, limit: int = 12) -> list:
    """numbered: [(number, task id)] still to do. One ✅ button each."""
    return rows([(f"✅ {n}", f"#tick {task_id} {view}") for n, task_id in numbered[:limit]])


def more_button(kind: str, shown: int, total: int) -> list:
    left = total - shown
    return [[(f"⬇️ Show more ({left})", f"#more {kind} {shown}")]] if left > 0 else []
