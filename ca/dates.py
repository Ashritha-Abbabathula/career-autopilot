"""Find the day a sentence is asking about: 'the 10th', '10 dec', 'friday', 'tomorrow'. No model needed."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from .replan import parse_day

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b", re.I)
_MONTH_DAY = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
_ORDINAL = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)
_ON_NUMBER = re.compile(r"\b(?:on|for)\s+(?:the\s+)?(\d{1,2})\b(?!\s*(?:h|hr|hour|min|%|:))", re.I)
_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_WORDS = re.compile(r"\b(day after tomorrow|tomorrow|tmrw|tmr|today|tonight|yesterday|weekend|"
                    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.I)


def _make(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _with_month(day: int, month_name: str, today: date) -> Optional[date]:
    month = MONTHS.index(month_name.lower()[:3]) + 1
    found = _make(today.year, month, day)
    if found and (today - found).days > 90:              # 'jan 5' said in December means next January
        found = _make(today.year + 1, month, day)
    return found


def _day_of_month(day: int, today: date) -> Optional[date]:
    """'the 10th': this month if it has not passed, otherwise next month."""
    if day >= today.day:
        return _make(today.year, today.month, day)
    year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return _make(year, month, day)


def find_day(text: str, today: date) -> Optional[date]:
    t = (text or "").lower()
    m = _ISO.search(t)
    if m:
        return parse_day(m.group(1), today)
    m = _DAY_MONTH.search(t)
    if m:
        return _with_month(int(m.group(1)), m.group(2), today)
    m = _MONTH_DAY.search(t)
    if m:
        return _with_month(int(m.group(2)), m.group(1), today)
    m = _ORDINAL.search(t)
    if m:
        return _day_of_month(int(m.group(1)), today)
    m = _WORDS.search(t)
    if m:
        word = m.group(1)
        return today - timedelta(days=1) if word == "yesterday" else parse_day(word, today)
    m = _ON_NUMBER.search(t)
    if m:
        return _day_of_month(int(m.group(1)), today)
    return None
