"""The conversation core: one message in, one reply queued. No network, no model here.

Later steps register handlers for more commands (today, week, apps, done, push...).
Unregistered commands get an honest "not set up yet" instead of a guess.
"""
from __future__ import annotations

import difflib
from datetime import datetime
from typing import Callable, Dict, Optional

from . import approvals, db, drafts, intents, journal, outbox, planner, schedule, uistate, ui
from .approvals import ApprovalError, Executors
from .llm import NoModel
from .router import Command, parse

# commands that change something, so one 'undo' can take each of them back
JOURNALED = ("done", "skip_task", "push", "free", "applied", "addlink", "triage", "reopen", "startfresh", "sent", "skip", "edit")
TYPOS = ("today", "week", "pending", "drafts", "apps", "sheet", "help", "undo", "history", "backup", "backups",
         "status", "pause", "resume", "focus", "digest", "calendar", "scorecard", "inbox")

Handler = Callable[["App", Command, datetime], str]


class App:
    def __init__(self, conn, owner: str, executors: Optional[Executors] = None, tz_name: str = "Asia/Kolkata",
                 model=None, private_dir: str = "", http=None, leetcode_user: str = "", output_dir: str = "", github_user: str = ""):
        self.conn = conn
        self.owner = owner
        self.tz_name = tz_name
        self.private_dir = private_dir
        self.output_dir = output_dir or private_dir
        self.attachments = []                  # (filename, bytes, caption) to send as files after the reply
        self.buttons = []                      # rows of (label, command) under the reply
        self.http = http
        self.leetcode_user = leetcode_user
        self.github_user = github_user
        self.model = model or NoModel()
        self.executors = executors or Executors()
        self.gmail = drafts.Gmail()             # set up by run.py when Gmail details are in .env
        self.fetch_mail = None                  # (after_uid, today) -> new mail; set up by run.py
        self.sheet_url = ""                     # the Sheet's own script; set up by run.py
        self.schedule_url = ""                  # the study plan Sheet's script; set up by run.py
        self.handlers: Dict[str, Handler] = {}

    def register(self, kind: str, fn: Handler) -> None:
        self.handlers[kind] = fn

    # ---- entry point -------------------------------------------------
    def handle(self, raw: str, now: datetime, channel: str = "chat") -> str:
        """Log the message, work out the reply, queue it, and return its text."""
        schedule.refresh(self, now)                            # ticks made in the Sheet count
        uistate.sync_tasks_from_state(self.conn)               # or on the calendar page, without a Sheet
        db.add_message(self.conn, "in", raw or "", channel=channel, now=now)
        self.buttons = []
        before = self._change_mark()
        reply = self._reply(parse(raw), now)
        if self._change_mark() != before:                      # a new change, or one taken back
            schedule.refresh(self, now, 0)                     # write the change to the Sheet at once
        outbox.enqueue(self.conn, self.owner, reply, "reply", now=now, buttons=self.buttons)
        return reply

    def _reply(self, cmd: Command, now: datetime) -> str:
        if cmd.kind not in JOURNALED:
            return self._run(cmd, now)
        before = self._last_entry()
        with journal.recorded(self.conn, now):
            reply = self._run(cmd, now)
        if self._last_entry() != before:
            self.buttons = self.buttons + [[("↩️ Undo", f"#undo {self._last_entry()}")]]
        return reply

    def _change_mark(self):
        return tuple(self.conn.execute("SELECT MAX(id), SUM(undone) FROM plan_changes").fetchone())

    def _last_entry(self):
        return self.conn.execute("SELECT MAX(id) FROM plan_changes").fetchone()[0]

    def _run(self, cmd: Command, now: datetime) -> str:
        try:
            if cmd.kind == "empty":
                return "👋 Send `help` to see what I can do."
            if cmd.kind == "help":
                self.buttons = [list(row) for row in ui.HELP_BUTTONS]
                return ui.help_text()
            if cmd.kind == "pause":
                db.set_paused(self.conn, True)
                return "⏸ Paused. I won't message you on my own or approve anything until you send `resume`."
            if cmd.kind == "resume":
                db.set_paused(self.conn, False)
                return "▶️ Resumed. I'm back."
            if cmd.kind == "inbox":
                return self._inbox()
            if cmd.kind == "skip" and cmd.number is not None and not cmd.args.get("id") \
                    and ui.last_kind(self.conn) == "tasks" and "skip_task" in self.handlers:
                return self.handlers["skip_task"](self, Command("skip_task", args={"task": str(cmd.number)}), now)
            if cmd.kind in ("yes", "skip", "later", "edit"):
                return self._answer(cmd, now)
            fn = self.handlers.get(cmd.kind)
            if fn is not None:
                return fn(self, cmd, now)
            if cmd.kind == "undo":
                return self._undo(now)
            if cmd.kind == "free_text":
                return self._free_text(cmd, now)
            return "🛠 That one is not set up yet. Send `help` to see what I can do."
        except ApprovalError as exc:
            return str(exc)

    # ---- approvals ---------------------------------------------------
    def _inbox(self) -> str:
        rows = list(reversed(approvals.pending(self.conn)))
        if not rows:
            return "📭 Nothing is waiting for you."
        ui.remember(self.conn, "drafts", [r["id"] for r in rows])
        lines = [f"📬 **{len(rows)} waiting**", ""] + [f"{n}. {ui.clean(r['summary'])}" for n, r in enumerate(rows, 1)]
        lines += ["", "Send `yes 1`, `skip 1`, `later 1` or `edit 1 <new text>`."]
        return "\n".join(lines)

    def _target(self, cmd: Command) -> int:
        if cmd.number is not None:
            picked = None if cmd.args.get("id") else ui.pick(self.conn, "drafts", cmd.number)
            return picked if picked is not None else cmd.number
        rows = approvals.pending(self.conn)
        if len(rows) == 1:
            return rows[0]["id"]
        if not rows:
            raise ApprovalError("📭 Nothing is waiting for you.")
        raise ApprovalError("More than one is waiting. Say which, like `yes 2`. Send `inbox` to see them.")

    def _answer(self, cmd: Command, now: datetime) -> str:
        n = self._target(cmd)
        row = approvals.get(self.conn, n)
        name = ui.clean(row["summary"]) if row is not None else f"item {n}"
        if cmd.kind == "yes":
            return approvals.approve(self.conn, n, self.executors, now=now) or f"✅ Done: {name}"
        if cmd.kind == "skip":
            approvals.reject(self.conn, n, now=now)
            drafts.close_task(self.conn, n, "skipped")
            return f"🙈 Skipped: {name}"
        if cmd.kind == "later":
            approvals.later(self.conn, n)
            return f"👌 Okay, it stays waiting: {name}"
        if not cmd.text:
            raise ApprovalError("Tell me the new text, like `edit 1 shorter version`.")
        approvals.edit(self.conn, n, cmd.text)
        return f"✏️ Updated: {name}"

    def _undo(self, now: datetime) -> str:
        row = approvals.last_approved(self.conn)
        if row is None:
            return "There is nothing to undo."
        return approvals.undo(self.conn, row["id"], self.executors, now=now)

    # ---- free text ---------------------------------------------------
    def _free_text(self, cmd: Command, now: datetime) -> str:
        """Catch a typo, else ask the model what was meant, then run it like a typed command."""
        word = cmd.text.strip().lower().strip(" .!?")
        close = difflib.get_close_matches(word, TYPOS, n=1, cutoff=0.75) if len(word.split()) == 1 else []
        if close and close[0] != word:
            self.buttons = [[(f"Yes, {close[0]}", close[0]), ("❓ Help", "help")]]
            return f"🤔 Did you mean **{close[0]}**?"
        from .handlers import local_date
        today = local_date(self, now)
        titles = [t["title"] for t in planner.tasks_on(self.conn, today, include_done=False)]
        intent = intents.interpret(self.model, cmd.text, today, titles)
        if intent.command is None or intent.command.kind == "free_text":
            if intent.ask:
                return intent.ask
            self.buttons = [[("❓ Show what I can do", "help")]]
            return "🤔 I didn't catch that. Send `help` to see what I can do."
        return self._reply(intent.command, now)
