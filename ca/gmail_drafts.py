"""Put a draft into the owner's Gmail Drafts folder. It can only save drafts: there is no sending code here.

Uses Gmail's IMAP with an app password the owner creates and puts in .env herself.
"""
from __future__ import annotations

import imaplib
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Optional

HOST = "imap.gmail.com"


class GmailError(RuntimeError):
    """Safe to show: never contains the password."""


def build_message(sender: str, to: str, subject: str, body: str, attachment: Optional[Path] = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    if to:
        msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment and Path(attachment).is_file():
        msg.add_attachment(Path(attachment).read_bytes(), maintype="application", subtype="pdf",
                           filename=Path(attachment).name)
    return msg


def _drafts_folder(conn) -> str:
    """The Drafts folder is marked \\Drafts whatever language the account uses."""
    status, lines = conn.list()
    if status == "OK":
        for raw in lines or []:
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            if "\\Drafts" in line:
                return line.rsplit(' "', 1)[-1].rstrip('"')
    return "[Gmail]/Drafts"


def save_draft(address: str, app_password: str, message: EmailMessage,
               connect: Optional[Callable] = None) -> None:
    connect = connect or (lambda: imaplib.IMAP4_SSL(HOST, timeout=40))
    try:
        conn = connect()
    except OSError:
        raise GmailError("I could not reach Gmail. Check the internet and try again.") from None
    try:
        try:
            conn.login(address, app_password.replace(" ", ""))
        except imaplib.IMAP4.error:
            raise GmailError("Gmail refused the sign-in. Check GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env.") from None
        status, _ = conn.append(f'"{_drafts_folder(conn)}"', "(\\Draft)", imaplib.Time2Internaldate(time.time()),
                                message.as_bytes())
        if status != "OK":
            raise GmailError("Gmail did not accept the draft.")
    finally:
        try:
            conn.logout()
        except Exception:
            pass
