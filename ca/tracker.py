"""The application tracker: one row per thing the owner might apply to or has applied to.

The CSV layout matches the owner's spreadsheet, so the same file can be opened in
Excel or Google Sheets, edited there, and imported back.
"""
from __future__ import annotations

import csv
import re
from datetime import date
from pathlib import Path
from typing import List, Optional

from . import ui

FIELDS = ["organisation", "role_or_programme", "location", "source_link", "date_found", "deadline",
          "match_note", "decision", "resume_version", "date_applied", "method", "contact", "status",
          "next_action", "next_action_date", "notes"]
CSV_HEADER = ["id"] + FIELDS
DECISIONS = {"APPLY", "MAYBE", "SKIP", "WATCH", "APPLY LATER"}
# Statuses that mean the application has left her hands.
SUBMITTED = {"applied", "submitted", "interview", "offer", "rejected", "accepted", "withdrawn"}


def _clean(fields: dict) -> dict:
    out = {}
    for key, value in fields.items():
        if key not in FIELDS:
            raise ValueError(f"unknown tracker field: {key}")
        out[key] = "" if value is None else str(value).strip()
    if "decision" in out:
        d = out["decision"].upper()
        out["decision"] = d if d in DECISIONS else "MAYBE"
    if "status" in out and not out["status"]:
        out["status"] = "not started"
    return out


def add(conn, organisation: str, role_or_programme: str, **fields) -> int:
    row = _clean({"organisation": organisation, "role_or_programme": role_or_programme, **fields})
    if not row["organisation"] or not row["role_or_programme"]:
        raise ValueError("an application needs an organisation and a role or programme")
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cur = conn.execute(f"INSERT INTO applications ({cols}) VALUES ({marks})", list(row.values()))
    conn.commit()
    return cur.lastrowid


def get(conn, app_id: int):
    return conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()


def find(conn, organisation: str, role_or_programme: str):
    return conn.execute(
        "SELECT * FROM applications WHERE lower(organisation) = lower(?) AND lower(role_or_programme) = lower(?)",
        (organisation.strip(), role_or_programme.strip())).fetchone()


_STOP = {"the", "of", "and", "for", "a", "an", "in", "at", "to", "summer", "intern", "internship", "program", "programme", "2026", "2027", "fellowship", "research"}


# words many different organisations share, so they do not make two of them the same one
_SHARED = {"science", "sciences", "computer", "institute", "indian", "technology", "university", "centre", "center", "lab", "labs"}


def _words(text: str) -> set:
    return {w for w in "".join(c.lower() if c.isalnum() else " " for c in text or "").split() if w not in _STOP and len(w) > 2}


def find_similar(conn, organisation: str, role_or_programme: str, link: str = ""):
    """An existing row that is almost certainly the same opportunity: same link, or the same organisation
    (one name contains the other, or they share a distinctive word) with overlapping role words."""
    rows = conn.execute("SELECT * FROM applications").fetchall()
    link = (link or "").strip().rstrip("/").lower()
    for r in rows:
        if link and (r["source_link"] or "").strip().rstrip("/").lower() == link:
            return r
    org, role = _words(organisation) - _SHARED, _words(role_or_programme)
    for r in rows:
        same_org = org & _words(r["organisation"])
        same_role = role & _words(r["role_or_programme"])
        if same_org and (same_role or not role or not _words(r["role_or_programme"])):
            return r
    return None


def update(conn, app_id: int, **fields) -> None:
    if get(conn, app_id) is None:
        raise KeyError(f"no application {app_id}")
    row = _clean(fields)
    if not row:
        return
    sets = ", ".join(f"{k} = ?" for k in row)
    conn.execute(f"UPDATE applications SET {sets} WHERE id = ?", list(row.values()) + [app_id])
    conn.commit()


def mark_applied(conn, app_id: int, today: date, method: str = "") -> None:
    fields = {"status": "applied", "date_applied": today.isoformat()}
    if method:
        fields["method"] = method
    update(conn, app_id, **fields)


def list_apps(conn, status: Optional[str] = None, decision: Optional[str] = None) -> List:
    sql, args = "SELECT * FROM applications WHERE 1=1", []
    if status:
        sql += " AND lower(status) = lower(?)"
        args.append(status)
    if decision:
        sql += " AND decision = ?"
        args.append(decision.upper())
    return conn.execute(sql + " ORDER BY id", args).fetchall()


def import_csv(conn, path) -> dict:
    """Read the owner's CSV. A row that matches an existing organisation and role updates it."""
    added = updated = skipped = 0
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        for raw in csv.DictReader(fh):
            fields = {k: (raw.get(k) or "") for k in FIELDS if k in raw}
            org, role = fields.get("organisation", "").strip(), fields.get("role_or_programme", "").strip()
            if not org or not role:
                skipped += 1
                continue
            existing = find(conn, org, role)
            if existing is None:
                add(conn, **fields)
                added += 1
            else:
                update(conn, existing["id"], **fields)
                updated += 1
    return {"added": added, "updated": updated, "skipped": skipped}


def _listed(conn, org: str, name: str, link: str) -> bool:
    """Already in the tracker: the same link, or the same organisation offering the same thing."""
    link, plain = link.rstrip("/").lower(), "internship" in name.lower()
    for r in conn.execute("SELECT * FROM applications"):
        if link and (r["source_link"] or "").rstrip("/").lower() == link:
            return True
        if r["organisation"].strip().lower() != org.lower():
            continue
        if r["role_or_programme"].strip().lower() == name.lower() or (plain and "internship" in r["role_or_programme"].lower()):
            return True
    return False


def add_found(conn, path, today: date) -> List[str]:
    """Bring the scout's relevant finds (APPLY and WATCH, still open) into the tracker. Each is added once.

    Returns the names added. A find already in the tracker, or removed by her later, is not added again."""
    p = Path(path)
    if not p.is_file():
        return []
    with p.open(newline="", encoding="utf-8-sig") as fh:
        finds = list(csv.DictReader(fh))
    added = []
    for f in finds:
        decision = (f.get("decision") or "").upper()
        name, org = (f.get("name") or "").strip(), (f.get("organiser") or f.get("name") or "").strip()
        if decision not in ("APPLY", "APPLY LATER", "WATCH") or not name:
            continue
        key = f"found_{f.get('id') or name}"
        if conn.execute("SELECT 1 FROM settings WHERE key = ?", (key,)).fetchone():
            continue
        deadline, status = (f.get("deadline") or "unknown").strip(), (f.get("status") or "").lower()
        dates_in = re.findall(r"\d{4}-\d{2}-\d{2}", deadline)
        if "closed" in f"{deadline} {status}".lower() or "passed" in status or (dates_in and max(dates_in) < today.isoformat()):
            continue
        link = (f.get("link") or "").strip()
        if not _listed(conn, org, name, link):
            add(conn, org, name, location=f.get("location", ""), source_link=link, date_found=f.get("date_found", ""),
                deadline=deadline, decision=decision, match_note=(f.get("reasoning") or "")[:200],
                status="watching" if decision == "WATCH" else "not started")
            added.append(name)
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, today.isoformat()))
    conn.commit()
    return added


def merge_csv(conn, path) -> dict:
    """Bring in rows that appeared in the CSV (the scout, or you in a spreadsheet). Existing rows keep
    what the database has; the CSV only fills fields the database left empty. Nothing is overwritten."""
    p = Path(path)
    if not p.is_file():
        return {"added": 0, "filled": 0}
    added = filled = 0
    with p.open(newline="", encoding="utf-8-sig") as fh:
        for raw in csv.DictReader(fh):
            fields = {k: (raw.get(k) or "") for k in FIELDS if k in raw}
            org, role = fields.get("organisation", "").strip(), fields.get("role_or_programme", "").strip()
            if not org or not role:
                continue
            existing = find(conn, org, role)
            if existing is None:
                add(conn, **fields)
                added += 1
                continue
            gaps = {k: v for k, v in fields.items() if v.strip() and not (existing[k] or "").strip()
                    and k not in ("status", "decision", "date_applied", "next_action", "next_action_date")}
            if gaps:
                update(conn, existing["id"], **gaps)
                filled += 1
    return {"added": added, "filled": filled}


def sync_csv(conn, path, write_path=None) -> dict:
    """Merge new CSV rows in, then write the database back out, so the file always shows the latest.
    On a server the scout's file (read) and the bot's own copy (write) are different files."""
    result = merge_csv(conn, path)
    if write_path is not None and Path(write_path).is_file() and Path(write_path) != Path(path):
        result["also_merged"] = merge_csv(conn, write_path)["added"]
    result["written"] = export_csv(conn, write_path or path)
    return result


def export_csv(conn, path) -> int:
    rows = list_apps(conn)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADER)
        for r in rows:
            writer.writerow([r[c] for c in CSV_HEADER])
    return len(rows)


def is_submitted(row) -> bool:
    return (row["status"] or "").strip().lower() in SUBMITTED


def ordered(conn) -> tuple:
    """(applied, to apply, watching), each with the closest closing date first."""
    def closing(r):
        found = re.search(r"\d{4}-\d{2}-\d{2}", r["deadline"] or "")
        return (found.group(0) if found else "9999-99-99", r["id"])

    rows = sorted((r for r in list_apps(conn) if r["status"] != "removed"), key=closing)
    applied = [r for r in rows if is_submitted(r)]
    to_apply = [r for r in rows if not is_submitted(r) and r["decision"] in ("APPLY", "APPLY LATER")]
    maybe = [r for r in rows if not is_submitted(r) and r["decision"] in ("MAYBE", "WATCH")]
    return applied, to_apply, maybe


def summary_text(conn, offset: int = 0, limit: int = ui.PAGE) -> str:
    """A short, honest picture: what to apply to, what is applied, what is waiting."""
    applied, to_apply, maybe = ordered(conn)
    flat = [("🎯 To apply", r) for r in to_apply] + [("📤 Applied", r) for r in applied] + [("👀 Watching", r) for r in maybe]
    if not flat:
        return "Your tracker is empty. Send `add <link>` with an internship page."
    lines = [f"**Applied: {len(applied)} | To apply: {len(to_apply)} | Watching: {len(maybe)}**"]
    group = None
    for number, (title, r) in enumerate(flat[offset:offset + limit], offset + 1):
        if title != group:
            group = title
            lines += ["", f"**{title}**"]
        extra = ""
        if title == "📤 Applied":
            extra = f" ({r['status']}" + (f", {r['date_applied']}" if r["date_applied"] else "") + ")"
        elif title == "🎯 To apply" and r["deadline"]:
            extra = f" (closes {r['deadline']})"
        lines.append(f"{number}. {ui.clean(r['organisation'])}: {ui.clean(r['role_or_programme'])}{extra}")
    return "\n".join(lines)
