"""Senders: the only code that talks to a messaging channel. Replaceable and fakeable.

A sender raises on failure; the outbox decides what that means. The real WhatsApp
sender is added in step CA-7; until then everything runs against these.
"""
from __future__ import annotations

from typing import List, Protocol, Tuple


class Sender(Protocol):
    def send_text(self, to: str, body: str) -> None: ...
    def send_template(self, to: str, template_name: str, body: str) -> None: ...


class FakeSender:
    """Records what would be sent. Used by tests and the local simulator."""

    def __init__(self, fail: bool = False):
        self.sent: List[Tuple[str, str, str]] = []   # (kind, to, body)
        self.fail = fail
        self.buttons: list = []                      # buttons of the messages that had any
        self.edits: list = []
        self.taps: list = []

    def send_text(self, to: str, body: str, buttons=None) -> None:
        if self.fail:
            raise RuntimeError("simulated failure")
        self.sent.append(("text", to, body))
        if buttons:
            self.buttons.append(buttons)

    def edit_text(self, message_id: int, body: str, buttons=None) -> None:
        self.edits.append((message_id, body, buttons))

    def answer_tap(self, callback_id: str, note: str = "") -> None:
        self.taps.append((callback_id, note))

    def send_template(self, to: str, template_name: str, body: str) -> None:
        if self.fail:
            raise RuntimeError("simulated failure")
        self.sent.append(("template:" + template_name, to, body))


class ConsoleSender(FakeSender):
    """Prints instead of sending; for the chat simulator."""

    def send_text(self, to: str, body: str, buttons=None) -> None:
        super().send_text(to, body, buttons)
        print(body)

    def send_template(self, to: str, template_name: str, body: str) -> None:
        super().send_template(to, template_name, body)
        print(body)
