"""Telegram Bot API: send messages and read new ones by long polling (no webhook, no public address).

The bot token appears only in the request URL, which this code never logs or puts in an error.
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import ui

API = "https://api.telegram.org/bot{token}/{method}"
LIMIT = 4000          # Telegram's hard limit is 4096 characters per message
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")


class TelegramError(RuntimeError):
    """Safe to log: carries only the HTTP status, never the URL or token."""


@dataclass(frozen=True)
class Tap:
    """A press on a button under a message."""
    data: str
    message_id: int
    callback_id: str


def split_text(text: str, limit: int = LIMIT) -> List[str]:
    text = text or ""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return [p for p in parts if p] or [""]


def as_html(text: str) -> str:
    """Escape everything, then allow only **bold** and `code`."""
    safe = html.escape(text, quote=False)
    return _CODE.sub(r"<code>\1</code>", _BOLD.sub(r"<b>\1</b>", safe))


def plain(text: str) -> str:
    return _CODE.sub(r"'\1'", _BOLD.sub(r"\1", text))


def _inline(buttons) -> dict:
    return {"inline_keyboard": [[{"text": label, "callback_data": data[:64]} for label, data in row] for row in buttons]}


class TelegramSender:
    def __init__(self, http, token: str, chat_id: str):
        if not token or not chat_id:
            raise ValueError("Telegram token and chat id are both needed")
        self.http, self._token, self.chat_id = http, token, chat_id

    def _call(self, method: str, body: dict) -> int:
        status, _ = self.http.request("POST", API.format(token=self._token, method=method), body=body, timeout=20)
        return status

    def _send(self, method: str, part: str, extra: dict) -> None:
        body = {"chat_id": self.chat_id, "disable_web_page_preview": True, **extra}
        status = self._call(method, {**body, "text": as_html(part), "parse_mode": "HTML"})
        if status == 400:                                   # formatting refused: the words still have to arrive
            status = self._call(method, {**body, "text": plain(part)})
        if status != 200:
            raise TelegramError(f"{method} failed with status {status}")

    def send_text(self, to: str, body: str, buttons=None) -> None:
        # Only the owner's chat is ever used, whatever "to" says.
        parts = split_text(body)
        for i, part in enumerate(parts):
            extra = {}
            if i == len(parts) - 1:
                extra["reply_markup"] = (_inline(buttons) if buttons else
                                         {"keyboard": [[{"text": t} for t in row] for row in ui.KEYBOARD],
                                          "resize_keyboard": True, "is_persistent": True})
            self._send("sendMessage", part, extra)

    def edit_text(self, message_id: int, body: str, buttons=None) -> None:
        """Rewrite a message already in the chat, so a ticked list updates where it is."""
        extra = {"message_id": message_id, "reply_markup": _inline(buttons or [])}
        self._send("editMessageText", split_text(body)[0], extra)

    def answer_tap(self, callback_id: str, note: str = "") -> None:
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": note[:180]})

    def set_menu(self) -> None:
        self._call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in ui.MENU]})

    def send_document(self, filename: str, content: bytes, caption: str = "") -> None:
        status, _ = self.http.post_file(API.format(token=self._token, method="sendDocument"),
                                        {"chat_id": self.chat_id, "caption": caption[:900]}, "document", filename, content)
        if status != 200:
            raise TelegramError(f"sendDocument failed with status {status}")

    def send_template(self, to: str, template_name: str, body: str) -> None:
        self.send_text(to, body)          # Telegram has no templates


def get_updates(http, token: str, offset: Optional[int], wait: int = 25) -> Tuple[bool, list]:
    """Returns (ok, [(update_id, chat_id, text or Tap)]). Updates with no text (stickers, photos) are still
    returned with empty text so their ids can be skipped over."""
    body = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
    if offset is not None:
        body["offset"] = offset
    status, text = http.request("POST", API.format(token=token, method="getUpdates"), body=body, timeout=wait + 10)
    if status != 200:
        return False, []
    try:
        data = json.loads(text)
        if not data.get("ok"):
            return False, []
        out = []
        for u in data["result"]:
            tap = u.get("callback_query")
            if tap:
                msg = tap.get("message") or {}
                chat = str((msg.get("chat") or {}).get("id", ""))
                if str((tap.get("from") or {}).get("id", "")) != chat:      # only a tap in one's own private chat
                    chat = ""
                out.append((int(u["update_id"]), chat,
                            Tap(str(tap.get("data") or ""), int(msg.get("message_id") or 0), str(tap.get("id") or ""))))
                continue
            msg = u.get("message") or {}
            out.append((int(u["update_id"]), str((msg.get("chat") or {}).get("id", "")), msg.get("text") or ""))
        return True, out
    except (ValueError, KeyError, TypeError):
        return False, []
