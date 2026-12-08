"""Understand a WhatsApp message: a small fixed grammar, no model involved.

Anything that is not in the grammar comes back as kind 'free_text' and is handled later by the
intent layer (the model), with the user asked on any doubt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from .dates import find_day
from .ui import KEYBOARD_WORDS

MENU_WORDS = {"today", "week", "apps", "inbox", "pause", "resume", "undo", "help", "focus", "digest", "scorecard", "calendar", "drafts", "sheet", "history", "backup", "backups", "status"}
_REPLY = re.compile(r"^(yes|y|ok|approve|skip|no|later|edit)\b\s*#?(\d+)?\s*(.*)$", re.I)
_PUSH = re.compile(r"^push\s+(.+?)\s+(?:to|until|till)\s+(.+)$", re.I)
_FREE = re.compile(r"^(?:i\s+(?:only\s+)?have\s+|only\s+|free\s+)?(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b(?:\s+(?:free|left|today))*$", re.I)
_DONE = re.compile(r"^done\s+(.+)$", re.I)
_ALL = re.compile(r"^(?:show\s+)?(?:me\s+)?(?:all\s+(?:my\s+|the\s+)?tasks?|all|everything)$", re.I)
_FRESH = re.compile(r"^(?:start\s+(?:over\s+)?fresh|clear\s+(?:the\s+|my\s+)?(?:backlog|pending))$", re.I)
_RESTORE = re.compile(r"^restore\s+(.+)$", re.I)
_STATUS = re.compile(r"^(?:are\s+you\s+(?:ok|okay|alive|working)|is\s+everything\s+(?:ok|okay|working))$", re.I)
_BUTTON = re.compile(r"^#(sent|show|skip|restore|startfresh|more|done|pushall)\b\s*(.*)$", re.S)
_SHOW = re.compile(r"^show\s+#?(\d+)$", re.I)
_APPLIED = re.compile(r"^applied\s+(?:to\s+|for\s+)?(.+)$", re.I)
_TRIAGE = re.compile(r"^(?:triage|check|look at)\s+(.+)$", re.I | re.S)
_LINK = re.compile(r"https?://\S+", re.I)
_POSTING = re.compile(r"\b(?:internship|interns?|fellowship|hackathon|scholarship|stipend|apply by|applications? (?:open|close))\b", re.I)
_SKIPTASK = re.compile(r"^skip\s+(?!#?\d+\b)(.+)$", re.I)

_SENT = re.compile(r"^(?:sent|posted)\s+#?(\d+)$", re.I)
_CHECKMAIL = re.compile(r"^(?:(?:check|read)\s+(?:my\s+|the\s+)?(?:mails?|e-?mails?)|(?:any\s+)?(?:new\s+)?(?:mails|replies))$", re.I)
_REMIND = re.compile(r"^(?:remind(?:er|ers| me)?|remainder|pending|backlog|"
                     r"what(?:'?s| is)?\s+(?:remaining|pending|overdue|left over)(?:\s+from\s+.*)?)$", re.I)
_ADD = re.compile(r"^(?:please\s+)?(?:add|track|save)\b", re.I)
_REOPEN = re.compile(r"^reopen\s+#?(.+)$", re.I)
_DRAFTS = re.compile(r"^(?:(?:show|send|give)\s+)?(?:me\s+)?(?:my\s+|the\s+|all\s+)?(?:(?:mail|email|linkedin)s?\s+)?drafts?$|^(?:my\s+)?(?:mails|emails)$", re.I)
_MAIL = re.compile(r"^(?:(?:write|draft|make|prepare)\s+(?:me\s+)?)?(?:a\s+|an\s+|the\s+)?(?:mail|email)\s+(?:for|to|about)?\s*(.+)$", re.I)
_SHEET = re.compile(r"\b(?:sheet|spreadsheet)\b", re.I)
_ASKS = re.compile(r"\b(?:what|whats|what's|show|plan|schedule|work|tasks?|to ?do|do i have|have i|anything|busy)\b", re.I)
_CHANGES = re.compile(r"\b(?:push|move|shift|done|skip|mark|add|remind|only|free|hours?|finished|completed|cancel|applied)\b", re.I)
_WEEK = re.compile(r"\b(?:this|the|next) week\b", re.I)


def _asks_about_a_day(text: str):
    """'what do i have on the 10th', '12 dec', 'friday': a question about one day, not a change to it."""
    if len(text) > 80 or _CHANGES.search(text):
        return False
    if find_day(text, date(2026, 1, 15)) is None:
        return False
    return bool(_ASKS.search(text)) or len(text.split()) <= 3


@dataclass(frozen=True)
class Command:
    kind: str                       # a menu word, yes, skip, later, edit, push, free, done, skip_task, free_text, empty
    number: int | None = None       # approval number for yes/skip/later/edit
    text: str = ""                  # remaining text (edit text, task name, original free text)
    args: dict = field(default_factory=dict)


def _button(text: str) -> Command:
    """A tapped button. Ids here are real ids, never positions in a list."""
    if text.split()[0] == "#undo":
        entry = text.split()[-1]
        return Command("undo", number=int(entry) if entry.isdigit() else None)
    m = _BUTTON.match(text)
    if not m:
        return Command("empty")
    kind, rest = m.group(1), m.group(2).strip()
    if kind in ("sent", "show", "skip") and rest.isdigit():
        return Command(kind, number=int(rest), args={"id": True})
    if kind == "restore":
        return Command("restore", args={"file": rest})
    if kind == "startfresh":
        return Command("startfresh", args={"sure": True})
    if kind == "more":
        what, _, offset = rest.partition(" ")
        return Command("more", args={"what": what, "offset": int(offset) if offset.isdigit() else 0})
    if kind == "done":
        return Command("done", args={"task": rest})
    if kind == "pushall":
        return Command("push", args={"task": "all", "to": "tomorrow", "day": rest})
    return Command("empty")


def parse(raw: str) -> Command:
    text = (raw or "").strip()
    if not text:
        return Command("empty")
    text = KEYBOARD_WORDS.get(text, text)
    if text.startswith("/"):                                  # Telegram's menu sends /today
        text = text[1:].split("@")[0].strip() or "help"
    if text.startswith("#"):
        return _button(text)
    word = text.lower().strip(" .!?")
    if word in MENU_WORDS:
        return Command(word)
    if word == "start":
        return Command("help")
    if _ALL.match(word):
        return Command("alltasks", text=text)
    if _FRESH.match(word):
        return Command("startfresh", text=text)
    if _STATUS.match(word):
        return Command("status", text=text)
    m = _RESTORE.match(text)
    if m:
        return Command("restore", args={"what": m.group(1).strip()}, text=text)
    m = _PUSH.match(text)
    if m:
        return Command("push", args={"task": m.group(1).strip(), "to": m.group(2).strip().lower()}, text=text)
    m = _SHOW.match(text)
    if m:
        return Command("show", number=int(m.group(1)), text=text)
    m = _APPLIED.match(text)
    if m:
        return Command("applied", args={"what": m.group(1).strip()}, text=text)
    m = _DONE.match(text)
    if m:
        return Command("done", args={"task": m.group(1).strip()}, text=text)
    m = _SKIPTASK.match(text)
    if m:
        return Command("skip_task", args={"task": m.group(1).strip()}, text=text)
    m = _FREE.match(text)
    if m:
        return Command("free", args={"hours": float(m.group(1))}, text=text)
    m = _REPLY.match(text)
    if m:
        verb = m.group(1).lower()
        kind = {"y": "yes", "ok": "yes", "approve": "yes", "no": "skip"}.get(verb, verb)
        number = int(m.group(2)) if m.group(2) else None
        rest = m.group(3).strip()
        if kind == "edit" and number is None:
            return Command("free_text", text=text)
        return Command(kind, number=number, text=rest)
    if _ADD.match(text) and _LINK.search(text):
        return Command("addlink", args={"link": _LINK.search(text).group(0).rstrip(".,)>")}, text=text)
    if _REMIND.match(text.strip(" .?!")):
        return Command("remind", text=text)
    if _CHECKMAIL.match(text.strip(" .?!")):
        return Command("checkmail", text=text)
    m = _REOPEN.match(text)
    if m:
        what = m.group(1).strip()
        if what.isdigit():
            return Command("reopen", number=int(what), text=text)
        return Command("reopen", args={"what": what}, text=text)
    m = _SENT.match(text)
    if m:
        return Command("sent", number=int(m.group(1)), text=text)
    if _DRAFTS.match(word):
        return Command("drafts", text=text)
    m = _MAIL.match(text)
    if m and len(text) <= 80:
        return Command("mail", args={"what": m.group(1).strip(" .?")}, text=text)
    if _SHEET.search(text) and len(text) <= 90 and not _LINK.search(text):
        return Command("sheet", text=text)
    if _asks_about_a_day(text):
        return Command("day", args={"text": text}, text=text)
    if _ASKS.search(text) and _WEEK.search(text) and len(text) <= 80 and not _CHANGES.search(text):
        return Command("week", text=text)
    m = _TRIAGE.match(text)
    if m and (_LINK.search(m.group(1)) or len(m.group(1)) > 80):
        return Command("triage", text=m.group(1).strip())
    if _LINK.search(text):
        return Command("triage", text=text)
    if len(text) > 120 and _POSTING.search(text):          # a pasted post with no link
        return Command("triage", text=text)
    return Command("free_text", text=text)
