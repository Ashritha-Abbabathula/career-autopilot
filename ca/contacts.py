"""Read an email address that a page itself publishes. Never guesses one and never reads social sites."""
from __future__ import annotations

import html
import re
from typing import Optional
from urllib.parse import urlparse

BLOCKED = ("linkedin.", "instagram.", "reddit.", "facebook.", "twitter.", "x.com", "github.com")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_AT = re.compile(r"\s*(?:\[|\(|\{)\s*at\s*(?:\]|\)|\})\s*", re.I)
_DOT = re.compile(r"\s*(?:\[|\(|\{)\s*dot\s*(?:\]|\)|\})\s*", re.I)
_USELESS = ("noreply", "no-reply", "donotreply", "webmaster", "privacy", "abuse", "example.", "sentry", "wixpress")
_PREFERRED = ("intern", "career", "recruit", "jobs", "hr", "student", "training", "hello", "info", "contact")


def allowed(url: str) -> bool:
    parts = urlparse(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or "." not in host or re.fullmatch(r"[\d.]+", host):
        return False
    return not any(host == b or host.endswith("." + b) or (b.endswith(".") and b in host) for b in BLOCKED)


def emails_in(page: str) -> list:
    text = _DOT.sub(".", _AT.sub("@", html.unescape(page or "")))
    found = []
    for m in _EMAIL.finditer(text):
        address = m.group(0).strip(".").lower()
        if address.rsplit(".", 1)[-1] in ("png", "jpg", "jpeg", "svg", "gif", "webp", "js", "css"):
            continue
        if any(word in address for word in _USELESS) or address in found:
            continue
        found.append(address)
    return found


def published_email(http, url: str) -> Optional[str]:
    """The best address on that page, or None. Addresses on the page's own domain come first."""
    if http is None or not allowed(url):
        return None
    status, page = http.request("GET", url, timeout=25)
    if status != 200:
        return None
    found = emails_in(page)
    if not found:
        return None
    host = (urlparse(url).hostname or "").lower()
    site = ".".join(host.split(".")[-3 if host.endswith((".ac.in", ".gov.in", ".co.in", ".res.in", ".org.in")) else -2:])

    def rank(address):
        local, domain = address.split("@", 1)
        own = domain == site or domain.endswith("." + site)
        purpose = next((i for i, w in enumerate(_PREFERRED) if w in local), len(_PREFERRED))
        return (not own, purpose)

    best = sorted(found, key=rank)[0]
    return None if rank(best)[0] else best               # only an address on the organisation's own domain
