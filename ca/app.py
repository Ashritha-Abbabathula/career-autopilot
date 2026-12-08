"""The conversation core: one message in, one reply queued. No network, no model here.

Later steps register handlers for more commands (today, week, apps, done, push...).
Unregistered commands get an honest "not set up yet" instead of a guess.
"""
from __future__ import annotations

from datetime import datetime
from typing import Callable, Dict, Optional

from . import approvals, db, drafts, intents, outbox, planner, uistate
from .approvals import ApprovalError, Executors
from .llm import NoModel
from .router import Command, parse

HELP = (
    "I can do these:\n"
    "today / week - your plan\n"
    "what do i have on the 10th - any day's plan\n"
    "sheet - the link to your Google Sheet, and the tracker as a file\n"
    "mail N (or mail ISRO) - write a personalised mail for that tracker row\n"
    "add <link> - research an internship or hackathon, track it and remind you\n"
    "remind - what is still pending from earlier days, and what is due\n"
    "drafts - mail and LinkedIn drafts waiting\n"
    "check mail - replies, interviews, deadlines and rejections ('reopen N' undoes one)\n"
    "sent N / posted N - when you have sent or posted one\n"
    "done <task> / skip <task> - tick or drop something from today\n"
    "push <task> to <day> - move it (tomorrow, saturday, a date)\n"
    "3 hours - I only have this much time today\n"
    "apps - what you have applied to\n"
    "applied N - mark that tracker row as applied\n"
    "show N - read an item in full (a draft email, say)\n"
    "focus - exam mode: only the morning card and evening check-in\n"
    "calendar - rebuild the calendar page\n"
    "digest - what the scout found\n"
    "(paste a link or post and I will judge it)\n"
    "inbox - things waiting for your yes\n"
    "yes N / skip N / later N / edit N <text> - answer an item\n"
    "undo - take back the last change\n"
    "pause / resume - stop or restart everything I do on my own\n"
    "help - this list"
)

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
        self.http = http
        self.leetcode_user = leetcode_user
        self.github_user = github_user
        self.model = model or NoModel()
        self.executors = executors or Executors()
        self.gmail = drafts.Gmail()             # set up by run.py when Gmail details are in .env
        self.fetch_mail = None                  # (after_uid, today) -> new mail; set up by run.py
        self.sheet_url = ""                     # the Sheet's own script; set up by run.py
        self.handlers: Dict[str, Handler] = {}

    def register(self, kind: str, fn: Handler) -> None:
        self.handlers[kind] = fn

    # ---- entry point -------------------------------------------------
    def handle(self, raw: str, now: datetime, channel: str = "chat") -> str:
        """Log the message, work out the reply, queue it, and return its text."""
        uistate.sync_tasks_from_state(self.conn)               # ticks made on the calendar page count
        db.add_message(self.conn, "in", raw or "", channel=channel, now=now)
        reply = self._reply(parse(raw), now)
        outbox.enqueue(self.conn, self.owner, reply, "reply", now=now)
        return reply

    def _reply(self, cmd: Command, now: datetime) -> str:
        try:
            if cmd.kind == "empty":
                return "Say 'help' to see what I can do."
            if cmd.kind == "help":
                return HELP
            if cmd.kind == "pause":
                db.set_paused(self.conn, True)
                return "Paused. I will not message you on my own or approve anything until you say 'resume'."
            if cmd.kind == "resume":
                db.set_paused(self.conn, False)
                return "Resumed."
            if cmd.kind == "inbox":
                return self._inbox()
            if cmd.kind in ("yes", "skip", "later", "edit"):
                return self._answer(cmd, now)
            fn = self.handlers.get(cmd.kind)
            if fn is not None:
                return fn(self, cmd, now)
            if cmd.kind == "undo":
                return self._undo(now)
            if cmd.kind == "free_text":
                return self._free_text(cmd, now)
            return f"'{cmd.kind}' is not set up yet."
        except ApprovalError as exc:
            return str(exc)

    # ---- approvals ---------------------------------------------------
    def _inbox(self) -> str:
        rows = approvals.pending(self.conn)
        if not rows:
            return "Nothing is waiting for you."
        lines = [f"{len(rows)} waiting:"] + [f"{r['id']}. {r['summary']}" for r in rows]
        lines.append("Reply 'yes N', 'skip N', 'later N' or 'edit N <text>'.")
        return "\n".join(lines)

    def _target(self, cmd: Command) -> int:
        if cmd.number is not None:
            return cmd.number
        rows = approvals.pending(self.conn)
        if len(rows) == 1:
            return rows[0]["id"]
        if not rows:
            raise ApprovalError("Nothing is waiting for you.")
        raise ApprovalError("More than one item is waiting. Say which, like 'yes 3'. Send 'inbox' to see them.")

    def _answer(self, cmd: Command, now: datetime) -> str:
        n = self._target(cmd)
        if cmd.kind == "yes":
            return approvals.approve(self.conn, n, self.executors, now=now) or f"Done: item {n}."
        if cmd.kind == "skip":
            approvals.reject(self.conn, n, now=now)
            drafts.close_task(self.conn, n, "skipped")
            return f"Skipped item {n}."
        if cmd.kind == "later":
            approvals.later(self.conn, n)
            return f"Okay, item {n} stays in your inbox."
        if not cmd.text:
            raise ApprovalError("Tell me the new text, like 'edit 3 shorter version'.")
        approvals.edit(self.conn, n, cmd.text)
        return f"Updated item {n}. Reply 'yes {n}' to approve it."

    def _undo(self, now: datetime) -> str:
        row = approvals.last_approved(self.conn)
        if row is None:
            return "There is nothing to undo."
        return approvals.undo(self.conn, row["id"], self.executors, now=now)

    # ---- free text ---------------------------------------------------
    def _free_text(self, cmd: Command, now: datetime) -> str:
        """Ask the model what she meant, then run it through the same handlers a typed command uses."""
        from .handlers import local_date
        today = local_date(self, now)
        titles = [t["title"] for t in planner.tasks_on(self.conn, today, include_done=False)]
        intent = intents.interpret(self.model, cmd.text, today, titles)
        if intent.command is None or intent.command.kind == "free_text":
            return intent.ask or "I did not understand that. Say 'help' to see what I can do."
        return self._reply(intent.command, now)
