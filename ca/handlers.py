"""Command handlers that are registered on the App. Each takes (app, command, now) and returns text."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from . import approvals, calendar_view, contacts, dates, db, deadlines, drafts as drafts_mod, facts as facts_mod, leetcode, planner, replan, tracker
from . import github as github_mod
from . import gmail_drafts as gmail_mod, inbox as inbox_mod
from . import research as research_mod
from . import clock as clk
from . import digest as digest_mod
from . import scorecard as scorecard_mod
from . import crew_triage as crew_mod
from . import triage as triage_mod
from .llm import ModelError

FOCUS_DAYS = 3


def local_date(app, now: datetime):
    return now.astimezone(clk.tzinfo_for(app.tz_name)).date()


def tracker_csv(app):
    return Path(app.private_dir) / "tracker" / "applications.csv" if app.private_dir else None


def tracker_out(app):
    return Path(app.output_dir) / "tracker" / "applications.csv" if app.output_dir else None


def sync_tracker(app) -> None:
    """Keep the shared CSV (read by the scout, mirrored to your Google Sheet) in step with the bot."""
    path = tracker_csv(app)
    if path is not None:
        try:
            tracker.sync_csv(app.conn, path, tracker_out(app))
        except OSError:
            pass                                          # a locked file must never break a reply


def apps(app, cmd, now: datetime) -> str:
    today = local_date(app, now)
    return tracker.summary_text(app.conn) + "\n\nDue soon:\n" + deadlines.text(app.conn, today)


def today(app, cmd, now: datetime) -> str:
    return planner.day_text(app.conn, local_date(app, now))


def week(app, cmd, now: datetime) -> str:
    return planner.week_text(app.conn, local_date(app, now))


def day(app, cmd, now: datetime) -> str:
    today_ = local_date(app, now)
    wanted = dates.find_day(cmd.args.get("text") or cmd.args.get("day", ""), today_)
    if wanted is None:
        return "Which day? Try 'what do i have on 12 dec' or 'friday'."
    return planner.day_text(app.conn, wanted, today_)


def sheet(app, cmd, now: datetime) -> str:
    """The Google Sheet link, plus the tracker itself as a file (the Sheet is refreshed by the scout)."""
    if not app.private_dir:
        return "I don't know where your tracker is (CA_PRIVATE_DIR is not set)."
    sync_tracker(app)
    csv_path = next((p for p in (tracker_out(app), tracker_csv(app)) if p and p.is_file()), None)
    if csv_path:
        app.attachments.append(("applications.csv", csv_path.read_bytes(), "Your tracker as of now."))
    link = sheet_link(app.private_dir)
    if not link:
        return "No Google Sheet is linked yet. Here is the tracker as a file."
    note = ("I keep it up to date." if app.sheet_url else
            "The morning scout updates the Sheet, so the attached file is the newest copy.")
    return f"Your Google Sheet:\n{link}\n\n{note}"


def draft_folders(app):
    mail = [Path(app.private_dir) / "tracker" / "outreach_drafts", Path(app.output_dir) / "tracker" / "outreach_drafts"]
    return mail, [Path(app.output_dir) / "linkedin" / "drafts"]


def sync_drafts(app, now: datetime) -> list:
    if not app.private_dir:
        return []
    mail, posts = draft_folders(app)
    return drafts_mod.sync(app.conn, mail, posts, local_date(app, now), app.gmail, now=now)


def write_due_mails(app, now: datetime, limit: int = 2) -> list:
    """Write the mail for any application that needs one and has none. Each is looked at once a day.

    Returns the organisations that need a mail but publish no address, so the owner can be told."""
    if not app.private_dir or not app.output_dir:
        return []
    today, folder = local_date(app, now), Path(app.output_dir) / "tracker" / "outreach_drafts"
    stuck, written = [], 0
    for row in tracker.list_apps(app.conn):
        key = f"mail_checked_{row['id']}"
        if written >= limit or db.get_setting(app.conn, key, "") == today.isoformat():
            continue
        if list(folder.glob(f"app-{row['id']}-*.md")) or not drafts_mod.wants_mail(row, app.http, today):
            db.set_setting(app.conn, key, today.isoformat())
            continue
        if not (drafts_mod.EMAIL.search(row["contact"] or "")
                or contacts.published_email(app.http, row["source_link"])):
            db.set_setting(app.conn, key, today.isoformat())
            if not db.get_setting(app.conn, f"mail_stuck_{row['id']}", ""):
                db.set_setting(app.conn, f"mail_stuck_{row['id']}", "told")
                stuck.append(row["organisation"])
            continue
        try:
            data = facts_mod.load(Path(app.private_dir) / "facts" / "facts.json")
            drafts_mod.compose(app.model, app.http, row, data, folder, today, require_model=True)
        except ModelError:
            continue                                   # try again on the next round
        except (ValueError, OSError) as exc:
            print(f"warning: could not write a mail ({type(exc).__name__})")
        else:
            written += 1
        db.set_setting(app.conn, key, today.isoformat())
    return stuck


def check_inbox(app, now: datetime) -> list:
    """Read new mail, update the tracker and add tasks. Returns one line per thing worth telling her."""
    if app.fetch_mail is None:
        return []
    today_ = local_date(app, now)
    last = int(db.get_setting(app.conn, "inbox_last_uid", "0") or 0)
    mails = app.fetch_mail(last, today_)
    written_to = {}
    for row in app.conn.execute("SELECT payload FROM approvals WHERE kind = 'email_draft'"):
        payload = json.loads(row["payload"])
        if payload.get("to"):
            written_to[payload["to"].lower()] = payload.get("title", payload["to"])
    lines, changed = [], False
    for mail_ in mails:
        found = inbox_mod.read(mail_, tracker.list_apps(app.conn), written_to, today_)
        if found is not None:
            lines.append(_act_on(app, found, today_, now))
            changed = changed or found.row_id is not None
        db.set_setting(app.conn, "inbox_last_uid", str(mail_.uid))
    if changed:
        sync_tracker(app)
    return lines


def _add_mail_task(app, title: str, day, now: datetime) -> None:
    app.conn.execute("INSERT INTO tasks (title, kind, planned_date, minutes, movable, source, created_at) "
                     "VALUES (?,?,?,?,1,'mail',?)", (title[:160], "touch", day.isoformat(), 15, now.isoformat(timespec="seconds")))
    app.conn.commit()


def _act_on(app, found, today_, now: datetime) -> str:
    subject = " ".join(found.mail.subject.split())[:80] or "(no subject)"
    row = tracker.get(app.conn, found.row_id) if found.row_id else None
    if found.kind == "rejected":
        if row is None:
            return f"{found.who} said no ('{subject}'). Nothing in your tracker to cross off."
        note = f"{row['notes']} | {today_.isoformat()} rejected by mail (was: {row['status']}): {subject}".strip(" |")
        tracker.update(app.conn, row["id"], status="rejected", next_action="", next_action_date="", notes=note)
        return (f"Rejected: {row['organisation']}, crossed off ('{subject}'). "
                f"If I got that wrong, send 'reopen {row['id']}'.")
    when = f", by {found.due.strftime('%d %b')}" if found.due else ""
    verb = {"interview": "Answer", "deadline": "Finish", "reply": "Reply to"}[found.kind]
    day_ = max(today_, found.due - timedelta(days=1)) if found.due and found.kind == "deadline" else today_
    _add_mail_task(app, f"{verb} {found.who}: {subject}{when}", day_, now)
    if row is not None:
        fields = {"next_action": f"{verb} the mail '{subject}'", "next_action_date": (found.due or today_).isoformat()}
        if found.kind == "interview":
            fields["status"] = "interview"
        tracker.update(app.conn, row["id"], **fields)
    label = {"interview": "Interview or test", "deadline": "Deadline", "reply": "Reply"}[found.kind]
    return f"{label}: {found.who} ('{subject}'{when}). Added to your tasks for {day_.strftime('%d %b')}."


def checkmail(app, cmd, now: datetime) -> str:
    if app.fetch_mail is None:
        return "I can't read your mail yet: add GMAIL_ADDRESS and GMAIL_APP_PASSWORD to .env."
    try:
        lines = check_inbox(app, now)
    except gmail_mod.GmailError as exc:
        return str(exc)
    return "\n".join(lines) if lines else "No new replies, interviews, deadlines or rejections in your mail."


def reopen(app, cmd, now: datetime) -> str:
    row = tracker.get(app.conn, cmd.number)
    if row is None or row["status"] != "rejected":
        return f"Application {cmd.number} is not marked rejected."
    was = re.findall(r"\(was: ([^)]*)\)", row["notes"] or "")
    tracker.update(app.conn, cmd.number, status=was[-1] if was else "applied")
    sync_tracker(app)
    return f"Reopened: {row['organisation']}."


def sheet_link(private_dir) -> str:
    id_file = Path(private_dir) / "tracker" / "SHEET_ID.txt"
    if not private_dir or not id_file.is_file():
        return ""
    return f"https://docs.google.com/spreadsheets/d/{id_file.read_text(encoding='utf-8').strip()}/edit"


def add_found(app, now: datetime) -> list:
    """The scout's relevant finds go into the tracker, and so into the Sheet."""
    if not app.private_dir:
        return []
    added = tracker.add_found(app.conn, Path(app.private_dir) / "tracker" / "opportunities.csv", local_date(app, now))
    if added:
        sync_tracker(app)
    return added


def addlink(app, cmd, now: datetime) -> str:
    """'add <link>': research the page and put it in the tracker and the Sheet."""
    link, today_ = cmd.args["link"], local_date(app, now)
    if not contacts.allowed(link):
        return "I don't open that site. Send me the official page of the internship or hackathon instead."
    info = research_mod.research(app.model, app.http, link, today_)
    row_id, new = research_mod.add_link(app.conn, info, link, today_)
    if not new:
        return f"That one is already number {row_id} in your tracker."
    sync_tracker(app)
    lines = [f"Added as number {row_id}: {info['organisation']}, {info['role']}" + (f" ({info['kind']})" if info["kind"] else ""),
             f"Deadline: {info['deadline'] or 'not found, check the page'}"]
    if info["location"]:
        lines.append(f"Where: {info['location']}")
    if info["eligibility"]:
        lines.append(f"Who can apply: {info['eligibility']}")
    if not info["read"]:
        lines.append("I could not read that page, so check the details yourself.")
    if info["warning"]:
        lines.append(f"Careful: {info['warning']}. I marked it SKIP.")
    lines.append("I will watch the page and remind you before the deadline.")
    return "\n".join(lines)


def remind(app, cmd, now: datetime) -> str:
    today_ = local_date(app, now)
    due = deadlines.upcoming(app.conn, today_, days=14)
    text = planner.left_over_text(app.conn, today_)
    if due:
        text += "\n\nDeadlines and follow-ups:\n" + "\n".join("- " + deadlines.label(i, today_) for i in due[:8])
    return text


def drafts(app, cmd, now: datetime) -> str:
    sync_drafts(app, now)
    return drafts_mod.list_text(app.conn)


def _find_row(app, what: str):
    rows = tracker.list_apps(app.conn)
    first = what.split(" ")[0].lstrip("#")
    exact = [r for r in rows if str(r["id"]) == first]
    return exact or [r for r in rows if what.lower() in (r["organisation"] + " " + r["role_or_programme"]).lower()]


def mail(app, cmd, now: datetime) -> str:
    """'mail 3' or 'mail ISRO': write a personalised draft for that tracker row."""
    what = cmd.args["what"]
    hits = _find_row(app, what)
    if not hits:
        return f"'{what}' is not in your tracker. Paste the link first and I will add it, or send 'apps' for the numbers."
    if len(hits) > 1:
        return "More than one match: " + "; ".join(f"{r['id']}. {r['organisation']}" for r in hits[:5]) + ". Say 'mail N'."
    try:
        data = facts_mod.load(Path(app.private_dir) / "facts" / "facts.json")
        path = drafts_mod.compose(app.model, app.http, hits[0], data, Path(app.output_dir) / "tracker" / "outreach_drafts",
                                  local_date(app, now))
    except (ValueError, OSError) as exc:
        return f"I could not write that mail: {exc}"
    sync_drafts(app, now)
    for row in approvals.pending(app.conn):
        if json.loads(row["payload"]).get("target_id") == path.name:
            return drafts_mod.show_text(row)
    return "I already wrote that one today. Send 'drafts' to see it."


def sent(app, cmd, now: datetime) -> str:
    row = approvals.get(app.conn, cmd.number)
    if row is None or row["kind"] not in ("email_draft", "linkedin_post"):
        return f"There is no draft {cmd.number}. Send 'drafts' to see them."
    if row["status"] != "pending":
        return f"Draft {cmd.number} is already closed."
    db.decide_approval(app.conn, cmd.number, "approved", now=now)
    drafts_mod.close_task(app.conn, cmd.number, "done")
    return f"Recorded: {row['summary']}. The task is ticked."


def _guard(fn):
    def wrapped(app, cmd, now):
        try:
            return fn(app, cmd, now)
        except replan.ReplanError as exc:
            return str(exc)
    return wrapped


def done(app, cmd, now: datetime) -> str:
    """Tick a planned task; if none matches, tick an application's next action instead."""
    try:
        return replan.done(app.conn, cmd.args["task"], local_date(app, now), now)
    except replan.ReplanError as exc:
        words = cmd.args["task"].lower()
        hits = [r for r in tracker.list_apps(app.conn)
                if r["next_action"] and (words in r["next_action"].lower() or words in r["organisation"].lower())]
        if len(hits) == 1:
            r = hits[0]
            tracker.update(app.conn, r["id"], next_action="", next_action_date="")
            sync_tracker(app)
            return f"Done: {r['organisation']}: {r['next_action']}. Cleared from your due list."
        if len(hits) > 1:
            return "More than one next action matches. Say 'done' with more of the words."
        return str(exc)


@_guard
def skip_task(app, cmd, now: datetime) -> str:
    return replan.skip(app.conn, cmd.args["task"], local_date(app, now), now)


@_guard
def push(app, cmd, now: datetime) -> str:
    return replan.push(app.conn, cmd.args["task"], cmd.args["to"], local_date(app, now), now)


@_guard
def free(app, cmd, now: datetime) -> str:
    return replan.free_hours(app.conn, cmd.args["hours"], local_date(app, now), now)


def undo(app, cmd, now: datetime) -> str:
    """Undo whichever happened last: a plan change or an approved item."""
    change = replan.last_change(app.conn)
    approved = approvals.last_approved(app.conn)
    if change is not None and (approved is None or change["ts"] >= (approved["decided_at"] or "")):
        return replan.undo_last(app.conn)
    return app._undo(now)


def triage(app, cmd, now: datetime) -> str:
    text, link = cmd.text, triage_mod.URL.search(cmd.text)
    if link and len(text) < 300:                      # a bare link says nothing: read the page behind it
        page = drafts_mod.page_text(app.http, link.group(0))
        text = f"{text}\n{page[:2500]}" if page else text
    verdict = crew_mod.triage_for_command(app.model, text, local_date(app, now).isoformat())  # the normal triage unless CA_USE_CREW=1
    row_id = triage_mod.add_to_tracker(app.conn, verdict, local_date(app, now).isoformat())
    if row_id:
        sync_tracker(app)
    return triage_mod.describe(verdict, row_id)


def applied(app, cmd, now: datetime) -> str:
    """'applied 3' or 'applied to Google': mark a tracker row as applied today."""
    what = cmd.args["what"].strip().rstrip(".")
    rows = tracker.list_apps(app.conn)
    first, _, method = what.partition(" ")
    row = next((r for r in rows if str(r["id"]) == first.lstrip("#")), None)
    if row is not None:
        method = method.strip()
    else:
        hits = [r for r in rows if what.lower() in (r["organisation"] + " " + r["role_or_programme"]).lower()]
        method = ""
        if len(hits) == 1:
            row = hits[0]
        elif len(hits) > 1:
            names = "; ".join(f"{r['id']}. {r['organisation']}: {r['role_or_programme']}" for r in hits[:5])
            return f"More than one match. Say 'applied N' with the number: {names}"
    if row is None:
        return f"I could not find '{what}' in your tracker. Send 'apps' to see the list, or paste the link and I will add it."
    if tracker.is_submitted(row):
        return f"#{row['id']} {row['organisation']} is already marked {row['status']}."
    tracker.mark_applied(app.conn, row["id"], local_date(app, now), method)
    sync_tracker(app)
    count = sum(1 for r in tracker.list_apps(app.conn) if tracker.is_submitted(r))
    return f"Marked applied: {row['organisation']}, {row['role_or_programme']}. That makes {count} applied in total."


def digest(app, cmd, now: datetime) -> str:
    return digest_mod.build_digest(app.conn, app.private_dir, local_date(app, now))


def scorecard(app, cmd, now: datetime) -> str:
    stats = leetcode.fetch_stats(app.http, app.leetcode_user, now) if app.http else None
    sent = scorecard_mod.outreach_sent(Path(app.private_dir)) if app.private_dir else None
    return scorecard_mod.build(app.conn, local_date(app, now), stats.solved_total if stats else None, sent)


def calendar(app, cmd, now: datetime) -> str:
    if not app.private_dir:
        return "I don't know where to save the calendar yet (CA_PRIVATE_DIR is not set)."
    if app.http:                                                  # refresh the past-activity days first
        calendar_view.save_history(app.conn, leetcode.fetch_history(app.http, app.leetcode_user), github_mod.fetch_history(app.http, app.github_user))
    path = calendar_view.write(app.conn, Path(app.output_dir or app.private_dir) / "calendar" / "live_calendar.html", local_date(app, now),
                               private_dir=app.private_dir)
    app.attachments.append(("calendar.html", path.read_bytes(),
                            "Open this file in your browser. Ticks made there stay on your device; tell me 'done <task>' so I know too."))
    head = ("Calendar sent as a file. On the same computer as the bot you can also open http://localhost:8765/ "
            "(ticks there are saved to me).\n\n")
    return head + planner.week_text(app.conn, local_date(app, now))


def focus(app, cmd, now: datetime) -> str:
    """Exam mode: while on, the bot sends only the morning card and the evening check-in."""
    if db.focus_active(app.conn, now):
        db.set_focus(app.conn, None)
        return "Focus mode off. Everything is back to normal."
    db.set_focus(app.conn, now + timedelta(days=FOCUS_DAYS))
    today_ = local_date(app, now)
    tasks = planner.tasks_on(app.conn, today_, include_done=False)
    first = tasks[0]["title"] if tasks else "nothing planned"
    return (f"Focus mode on for {FOCUS_DAYS} days: only the morning card and the evening check-in, nothing else. "
            f"Today's one thing: {first}. Send 'focus' again to turn it off.")


def show(app, cmd, now: datetime) -> str:
    row = approvals.get(app.conn, cmd.number)
    if row is None:
        return f"There is no item {cmd.number}."
    payload = json.loads(row["payload"])
    if row["kind"] in ("email_draft", "linkedin_post") and "title" in payload:
        return drafts_mod.show_text(row)
    if row["kind"] == "email_draft":
        body = payload.get("edited_text") or payload.get("body", "")
        return f"Item {row['id']} ({row['status']}), {payload.get('subject', '')}\n{payload.get('to_note', '')}\n\n{body}"
    return f"Item {row['id']} ({row['status']}): {row['summary']}"


def register_all(app) -> None:
    for kind, fn in (("calendar", calendar), ("scorecard", scorecard), ("digest", digest), ("triage", triage),
                     ("done", done), ("skip_task", skip_task), ("push", push), ("free", free), ("undo", undo),
                     ("apps", apps), ("today", today), ("week", week), ("applied", applied), ("focus", focus),
                     ("show", show), ("day", day), ("sheet", sheet), ("drafts", drafts), ("mail", mail), ("sent", sent), ("addlink", addlink), ("remind", remind), ("checkmail", checkmail), ("reopen", reopen)):
        app.register(kind, fn)
