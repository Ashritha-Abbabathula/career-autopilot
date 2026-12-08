"""Mail and LinkedIn drafts: pick them up, save mail into Gmail, and put a 'check and send' task on a day.

The bot never sends and never posts. A mail draft lands in Gmail Drafts (when Gmail is set up) or comes
with a link that opens it pre-filled. A LinkedIn draft comes with a link that opens LinkedIn's own composer.

Mail draft files (written by the bot or by the scout) look like:
    # DRAFT: Prof. Someone, Institute
    To: someone@institute.ac.in
    Subject: ...

    body
    ---
    notes to check before sending
A line "In-Gmail: yes" means it is already in Gmail, so it is not saved twice.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

from . import approvals, contacts, facts as facts_mod, gmail_drafts, planner
from .llm import ModelError, extract_json

PER_DAY = 2                     # new mails to check per day, so outreach stays at a human pace
SOURCE = "draft"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SPOKEN = re.compile(r"address\s+([A-Za-z0-9._%+-]+)\s+at\s+([A-Za-z0-9.-]+\.[A-Za-z]{2,})", re.I)


# ---- reading draft files --------------------------------------------------
def parse_mail(text: str, name: str = "") -> Optional[dict]:
    lines = text.replace("\r\n", "\n").split("\n")
    title, to, subject, body, notes, in_gmail = "", "", "", [], [], False
    state = "head"
    for line in lines:
        bare = line.strip().strip("*")
        if state == "head":
            if line.startswith("# "):
                title = re.sub(r"^DRAFT[^.:]*[.:]\s*", "", line[2:]).strip()
            elif bare.lower().startswith("to:"):
                found = EMAIL.search(bare)
                to = found.group(0) if found else ""
            elif bare.lower().startswith("in-gmail:"):
                in_gmail = bare.split(":", 1)[1].strip().lower() == "yes"
            elif bare.lower().startswith("subject:"):
                subject = bare.split(":", 1)[1].strip().strip("*").strip()
                state = "body"
            else:
                spoken = _SPOKEN.search(line)
                if spoken and not to:
                    to = f"{spoken.group(1)}@{spoken.group(2).rstrip('.')}"
        elif state == "body":
            if line.strip() == "---":
                state = "notes"
            else:
                body.append(line)
        else:
            notes.append(line)
    text_body = "\n".join(body).strip()
    if not subject or not text_body:
        return None
    if not title or title.lower() in ("for owner approval.", "not sent. for owner approval."):
        title = re.sub(r"^(startup-|\d{4}-\d{2}-\d{2}[_-])", "", Path(name).stem).replace("-", " ").replace("_", " ").strip().title()
    return {"title": title, "to": to, "subject": subject, "body": text_body,
            "notes": "\n".join(notes).strip(), "in_gmail": in_gmail}


# ---- links ----------------------------------------------------------------
def mail_link(to: str, subject: str, body: str) -> str:
    return ("https://mail.google.com/mail/?view=cm&fs=1&to=" + quote(to) + "&su=" + quote(subject)
            + "&body=" + quote(body))


def linkedin_link(post: str) -> str:
    return "https://www.linkedin.com/feed/?shareActive=true&text=" + quote(post)


# ---- the queue and the tasks ----------------------------------------------
def _known(conn) -> set:
    keys = set()
    for row in conn.execute("SELECT payload FROM approvals WHERE kind IN ('email_draft', 'linkedin_post')"):
        try:
            keys.add(str(json.loads(row["payload"]).get("target_id", "")))
        except ValueError:
            pass
    return keys


def _next_day(conn, today: date) -> date:
    day = today
    while conn.execute("SELECT COUNT(*) FROM tasks WHERE source = ? AND planned_date = ? AND title LIKE 'Check and send%'",
                       (SOURCE, day.isoformat())).fetchone()[0] >= PER_DAY:
        day += timedelta(days=1)
    return day


def _add_task(conn, title: str, day: date, approval_id: int) -> None:
    conn.execute("INSERT INTO tasks (title, kind, planned_date, minutes, movable, source, created_at, meta) "
                 "VALUES (?,?,?,?,1,?,?,?)",
                 (title, "touch", day.isoformat(), 10, SOURCE, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  json.dumps({"approval": approval_id})))
    conn.commit()


def task_for(conn, approval_id: int):
    for row in conn.execute("SELECT * FROM tasks WHERE source = ?", (SOURCE,)):
        if json.loads(row["meta"] or "{}").get("approval") == approval_id:
            return row
    return None


def close_task(conn, approval_id: int, status: str) -> None:
    row = task_for(conn, approval_id)
    if row is not None:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, row["id"]))
        conn.commit()


def roll_forward(conn, today: date) -> None:
    """A draft you have not checked stays on today's list until you do or skip it."""
    conn.execute("UPDATE tasks SET planned_date = ? WHERE source = ? AND status = 'todo' AND planned_date < ?",
                 (today.isoformat(), SOURCE, today.isoformat()))
    conn.commit()


class Gmail:
    """Settings for saving into Gmail. Empty means not set up: drafts then come with a link instead."""

    def __init__(self, address: str = "", password: str = "", resume: str = "", save=None):
        self.address, self.password, self.resume = address, password, resume
        self._save = save or gmail_drafts.save_draft

    @property
    def ready(self) -> bool:
        return bool(self.address and self.password)

    def put(self, mail: dict) -> None:
        attach = Path(self.resume) if self.resume else None
        message = gmail_drafts.build_message(self.address, mail["to"], mail["subject"], mail["body"], attach)
        self._save(self.address, self.password, message)


def sync(conn, mail_folders, linkedin_folders, today: date, gmail: Optional[Gmail] = None, now=None) -> List[int]:
    """Queue every draft file not seen before. Returns the new approval numbers."""
    gmail = gmail or Gmail()
    roll_forward(conn, today)
    known, new = _known(conn), []
    for folder in mail_folders:
        for path in sorted(Path(folder).glob("*.md")) if Path(folder).is_dir() else []:
            if path.name == "README.md" or path.name in known:
                continue
            mail = parse_mail(path.read_text(encoding="utf-8-sig", errors="replace"), path.name)
            if mail is None:
                continue
            payload = {"target_id": path.name, "subject": mail["subject"], "body": mail["body"], "to": mail["to"],
                       "title": mail["title"], "notes": mail["notes"], "in_gmail": mail["in_gmail"],
                       "to_note": f"To: {mail['to']}" if mail["to"] else "No published address: use their contact form."}
            number = approvals.create(conn, "email_draft", f"Mail to {mail['title']}: {mail['subject']}", payload, now=now)
            known.add(path.name)
            new.append(number)
            _add_task(conn, f"Check and send mail to {mail['title']} (draft {number})", _next_day(conn, today), number)
    for folder in linkedin_folders:
        for path in sorted(Path(folder).glob("*.txt")) if Path(folder).is_dir() else []:
            if path.name in known:
                continue
            post = path.read_text(encoding="utf-8-sig", errors="replace").strip()
            m = re.match(r"(\d{4}-\d{2}-\d{2})-(.+)", path.stem)
            when, what = (date.fromisoformat(m.group(1)), m.group(2).replace("-", " ").title()) if m else (today, path.stem)
            if not post or when < today - timedelta(days=14):
                continue
            number = approvals.create(conn, "linkedin_post", f"LinkedIn post: {what}",
                                      {"target_id": path.name, "body": post, "title": what}, now=now)
            known.add(path.name)
            new.append(number)
            _add_task(conn, f"Check and post on LinkedIn: {what} (draft {number})", max(when, today), number)
    save_to_gmail(conn, gmail)
    return new


def save_to_gmail(conn, gmail: Gmail) -> int:
    """Save every waiting mail that is not in Gmail yet. A failure is retried on the next run."""
    if not gmail.ready:
        return 0
    saved = 0
    for row in approvals.pending(conn):
        if row["kind"] != "email_draft":
            continue
        payload = json.loads(row["payload"])
        if payload.get("in_gmail") or "title" not in payload:
            continue
        try:
            gmail.put(payload)
        except gmail_drafts.GmailError as exc:
            print(f"warning: {exc}")
            break
        payload["in_gmail"] = True
        conn.execute("UPDATE approvals SET payload = ? WHERE id = ?", (json.dumps(payload, sort_keys=True), row["id"]))
        conn.commit()
        saved += 1
    return saved


# ---- what you read in Telegram ---------------------------------------------
def list_text(conn) -> str:
    rows = [r for r in approvals.pending(conn) if r["kind"] in ("email_draft", "linkedin_post")]
    if not rows:
        return "No drafts are waiting."
    lines = [f"{len(rows)} drafts waiting:"]
    for r in rows:
        task = task_for(conn, r["id"])
        when = date.fromisoformat(task["planned_date"]).strftime("%d %b") if task is not None else ""
        where = " (in Gmail)" if json.loads(r["payload"]).get("in_gmail") else ""
        lines.append(f"{r['id']}. {r['summary']}{where}" + (f" - check on {when}" if when else ""))
    lines.append("Send 'show N' to read one, 'sent N' or 'posted N' when you have, 'skip N' to drop it.")
    return "\n".join(lines)


def show_text(row) -> str:
    payload = json.loads(row["payload"])
    body = payload.get("edited_text") or payload.get("body", "")
    if row["kind"] == "linkedin_post":
        return (f"Draft {row['id']} ({row['status']}), LinkedIn\n\n{body}\n\n"
                f"Tap to open it in LinkedIn, ready to post or save:\n{linkedin_link(body)}\n\n"
                f"Then send 'posted {row['id']}'.")
    to = payload.get("to", "")
    where = ("It is in your Gmail drafts." if payload.get("in_gmail")
             else f"Tap to open it in Gmail, ready to send:\n{mail_link(to, payload.get('subject', ''), body)}")
    notes = f"\n\nCheck first: {payload['notes']}" if payload.get("notes") else ""
    return (f"Draft {row['id']} ({row['status']})\n{payload.get('to_note', '')}\nSubject: {payload.get('subject', '')}\n\n"
            f"{body}{notes}\n\n{where}\n\nAttach your resume, send it yourself, then send 'sent {row['id']}'.")


# ---- writing a new mail ----------------------------------------------------
PROMPT = """Write a short internship enquiry email from a third-year B.Tech student. Return ONE JSON object:
{{"subject": "...", "body": "..."}}
Rules: 90 to 150 words, plain short sentences, no buzzwords. Say why THIS organisation and role, using only the
details given. Mention one or two of her projects that fit this role best, using only the facts below: never
invent a result, a skill or a claim. Include the line [WRITE ONE SENTENCE OF YOUR OWN] where a personal reason
belongs. Ask one clear question about a May to July 2027 internship. End with her name: Ashritha Abbabathula.
Organisation: {organisation}
Role or programme: {role}
Location: {location}
Her facts:
{facts}"""
FACT_IDS = ("edu_vit", "pf1", "pf2", "kit1", "bs1", "hel1", "ca1")
FITS = (("hel1", ("isro", "space", "satellite", "solar", "drdo", "defence", "istrac", "ursc", "nrsc")),
        ("kit1", ("robot", "actuator", "vision", "automation", "manipulation")),
        ("bs1", ("embedded", "hardware", "sensor", "electronics", "chip", "semi")))


def best_fact(data: dict, about: str) -> str:
    """The project that fits what we are applying for, used when the model cannot write the mail."""
    text = about.lower()
    order = [fid for fid, words in FITS if any(w in text for w in words)] + ["pf1", "kit1", "hel1", "bs1"]
    return next((data["facts"][f]["text"] for f in order if data["facts"].get(f, {}).get("verified")), "")


def compose(model, http, row, data: dict, folder, today: date) -> Path:
    """Write a personalised draft file for one tracker row. The address comes only from the row or its own page."""
    known = [data["facts"][f]["text"] for f in FACT_IDS if data["facts"].get(f, {}).get("verified")]
    if not known:
        raise ValueError("there are no verified facts to write from")
    to = ""
    found = EMAIL.search(row["contact"] or "")
    if found:
        to = found.group(0)
    else:
        to = contacts.published_email(http, row["source_link"]) or ""
    organisation, role = row["organisation"], row["role_or_programme"]
    subject, body = "", ""
    prompt = PROMPT.format(organisation=organisation, role=role, location=row["location"] or "not stated",
                           facts="\n".join(f"- {t}" for t in known))      # private notes on the row never go in
    for _ in range(2):                                                    # the free model sometimes misses once
        try:
            answer = extract_json(model.generate(prompt, purpose="mail")) or {}
        except ModelError:
            continue
        subject, body = str(answer.get("subject", "")).strip(), str(answer.get("body", "")).strip()
        if len(body) >= 200:
            break
    if len(body) < 200 or facts_mod.lint(body):                  # model down or overreaching: use the plain version
        subject = f"Summer 2027 internship enquiry: {role}"[:120]
        body = (f"Dear {organisation} team,\n\nI am a third-year B.Tech student in AI & Robotics at VIT Chennai, "
                f"writing about {role}.\n\n[WRITE ONE SENTENCE OF YOUR OWN]\n\nOne project of mine that fits: {best_fact(data, organisation + ' ' + role)}\n\n"
                f"Is there an opening for May to July 2027? My resume is attached and my code is at "
                f"github.com/Ashritha-Abbabathula.\n\nThank you,\nAshritha Abbabathula")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"app-{row['id']}-{today.isoformat()}.md"
    address = f"To: {to}" if to else "To: none published"
    note = f"Official page: {row['source_link']}" if row["source_link"] else "Check the organisation's official page."
    path.write_text(f"# DRAFT: {organisation}\n{address}\nSubject: {subject or role}\n\n{body}\n---\n{note}\n",
                    encoding="utf-8")
    return path
