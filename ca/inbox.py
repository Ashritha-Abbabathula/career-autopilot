"""Read the application inbox and say what each relevant mail means. Plain rules only.

The mailbox is opened read-only (nothing is marked read, moved or deleted) and no mail text is sent to any
model or other service. A mail is one of: rejected, interview, deadline, reply (from someone she wrote to),
or nothing, which is ignored.
"""
from __future__ import annotations

import email
import html
import imaplib
import re
from dataclasses import dataclass
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from typing import List, Optional
from urllib.parse import urlparse

from . import dates, gmail_drafts, tracker

_SECURITY = re.compile(r"verification code|one[- ]time|\botp\b|password|sign[- ]?in|security alert|verify your (e-?mail|account)", re.I)
_ABOUT = re.compile(r"appli|intern|interview|fellowship|assessment|shortlist|candidat|position|research|project|opening|hackathon", re.I)
_REJECTED = re.compile(
    r"regret to inform|unfortunately[^.]{0,140}\b(not|unable)\b|\bnot (been )?(selected|shortlisted)\b|"
    r"will not be (moving|proceeding|taking)|not (be )?moving forward|(decided|chosen) to (move|proceed|go)( forward| ahead)? with other|"
    r"position has (already )?been filled|unable to offer|cannot offer|not able to (offer|accommodate|take)|"
    r"no (open )?(positions|openings|vacancies) (are )?(available|at)", re.I)
_INTERVIEW = re.compile(r"\binterview\b|online assessment|coding (test|round|challenge)|\bshortlisted\b|"
                        r"schedule a (call|meeting|chat)|next round", re.I)
_CUE = re.compile(r"\b(?:deadline|due|last date|before|by|until|till|closes?(?: on)?|on or before|scheduled (?:for|on)|on)\b[^.\n]{0,40}", re.I)
_GENERIC = {"science", "institute", "indian", "technologies", "technology", "labs", "lab", "academy", "academies", "robots",
            "robotics", "team", "other", "centre", "center", "university", "college", "software", "engineering", "careers"}


@dataclass(frozen=True)
class Mail:
    uid: int
    name: str
    address: str
    subject: str
    text: str
    sent: date
    bulk: bool = False


@dataclass(frozen=True)
class Finding:
    kind: str                       # rejected, interview, deadline, reply
    mail: Mail
    row_id: Optional[int] = None
    who: str = ""
    due: Optional[date] = None


def fresh_text(body: str) -> str:
    """The new part of a mail: quoted history below a reply is not what they said."""
    body = re.split(r"\n\s*On .{5,120}wrote:|\n-{2,}\s*Original Message", body.replace("\r\n", "\n"))[0]
    return "\n".join(l for l in body.split("\n") if not l.lstrip().startswith(">"))


def due_date(text: str, sent: date) -> Optional[date]:
    """The first date, not already past when the mail was sent, that follows a word like 'by' or 'deadline'."""
    for cue in _CUE.finditer(text):
        found = dates.find_day(cue.group(0), sent)
        if found and sent <= found <= sent + timedelta(days=200):
            return found
    return None


def match_row(mail: Mail, rows) -> Optional[object]:
    """The one tracker row this mail is about, or None when it is unclear."""
    domain = mail.address.rsplit("@", 1)[-1].lower()
    head = f"{mail.name} {mail.subject}".lower()
    hits = []
    for r in rows:
        words = tracker._words(r["organisation"]) - _GENERIC
        host = (urlparse(r["source_link"] or "").hostname or "").lower().removeprefix("www.")
        if ((host and (domain == host or host.endswith("." + domain) and domain.count(".")))
                or any(w in domain.split(".") for w in words)
                or r["organisation"].lower() in f"{head} {mail.text.lower()}"
                or any(re.search(rf"\b{re.escape(w)}\b", head) for w in words)):
            hits.append(r)
    return hits[0] if len(hits) == 1 else None


def read(mail: Mail, rows, written_to: dict, today: date) -> Optional[Finding]:
    """What one mail means. written_to maps an address she mailed to the name she wrote to."""
    text = fresh_text(mail.text)
    whole = f"{mail.subject}\n{text}"
    person = written_to.get(mail.address.lower(), "")
    row = match_row(mail, rows)
    if _SECURITY.search(mail.subject) or (not person and (_SECURITY.search(whole) or not _ABOUT.search(whole))):
        return None
    row_id = row["id"] if row is not None else None
    who = person or (row["organisation"] if row is not None else mail.name or mail.address)
    if _REJECTED.search(whole):
        return Finding("rejected", mail, row_id, who) if (row_id or person) else None
    if mail.bulk and row_id is None and not person:
        return None                                       # newsletters and job alerts are the scout's job
    due = due_date(whole, mail.sent)
    if due and due < today:
        due = None
    if _INTERVIEW.search(whole) and not mail.bulk:
        return Finding("interview", mail, row_id, who, due)
    if due and (row_id or person):
        return Finding("deadline", mail, row_id, who, due)
    if person:
        return Finding("reply", mail, row_id, who)
    return None


def _plain(message) -> str:
    plain, rich = [], []
    for part in message.walk():
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        data = part.get_payload(decode=True) or b""
        try:
            chunk = data.decode(part.get_content_charset() or "utf-8", "replace")
        except LookupError:
            chunk = data.decode("utf-8", "replace")
        (plain if part.get_content_subtype() == "plain" else rich).append(chunk)
    if plain:
        return "\n".join(plain)
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", "\n".join(rich))
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def parse(uid: int, raw: bytes) -> Mail:
    message = email.message_from_bytes(raw)
    header = lambda key: str(make_header(decode_header(message.get(key, ""))))
    name, address = parseaddr(header("From"))
    try:
        sent = parsedate_to_datetime(message.get("Date", "")).date()
    except (TypeError, ValueError):
        sent = date.today()
    return Mail(uid, name, address.lower(), header("Subject"), _plain(message)[:20000], sent,
                bool(message.get("List-Unsubscribe")))


def fetch(address: str, app_password: str, after_uid: int, today: date, connect=None, limit: int = 60) -> List[Mail]:
    """New inbox mail since after_uid (the first time: the last two weeks), oldest first."""
    connect = connect or (lambda: imaplib.IMAP4_SSL(gmail_drafts.HOST, timeout=40))
    try:
        conn = connect()
    except OSError:
        raise gmail_drafts.GmailError("I could not reach Gmail. Check the internet and try again.") from None
    try:
        try:
            conn.login(address, app_password.replace(" ", ""))
        except imaplib.IMAP4.error:
            raise gmail_drafts.GmailError("Gmail refused the sign-in. Check GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env.") from None
        conn.select("INBOX", readonly=True)
        since = (today - timedelta(days=14)).strftime("%d-%b-%Y")
        query = ("UID", f"{after_uid + 1}:*") if after_uid else ("SINCE", since)
        status, data = conn.uid("search", None, *query)
        uids = [int(u) for u in (data[0] or b"").split() if int(u) > after_uid] if status == "OK" else []
        mails = []
        for uid in sorted(uids)[:limit]:
            status, parts = conn.uid("fetch", str(uid), "(BODY.PEEK[])")
            if status == "OK" and parts and isinstance(parts[0], tuple):
                mails.append(parse(uid, parts[0][1]))
        return mails
    except (imaplib.IMAP4.error, OSError):
        raise gmail_drafts.GmailError("Gmail stopped answering. I will try again.") from None
    finally:
        try:
            conn.logout()
        except Exception:
            pass
