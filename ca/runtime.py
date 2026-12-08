"""The running bot: pick up new Telegram messages, run due jobs, send what the outbox allows.

poll_once and tick take everything they need as arguments, so tests drive them with a fake
clock, fake http and fake sender.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from . import clock as clk
from . import handlers
from . import calendar_view, deadlines, research, uistate, db, digest, facts as facts_mod, replan, github, leetcode, linkedin, mentor, nudges, outbox, planner, scheduler, scorecard, sheet, telegram, tracker
from .chat import step

BUILDERS = {}          # extra jobs (for example the weekly scorecard) register a text builder here
BUILT_IN = ("history_sync", "deadline_alert", "page_watch", "tracker_sync", "digest", "calendar_refresh", "mentor", "linkedin_draft",
            "scorecard", "morning_card", "checkin", "streak_nudge", "streak_last_call")
QUIET_JOBS = ("history_sync", "tracker_sync", "calendar_refresh")     # never message her
FOCUS_ALLOWED = ("morning_card", "checkin", "deadline_alert")                      # the only messages that survive focus mode
EXAM_WEEK_CAP = 5


def build_job_text(name, conn, http, cfg, now, today, app=None):
    """Text for a due job, or None when there is nothing worth saying."""
    if name == "history_sync":
        calendar_view.save_history(conn, leetcode.fetch_history(http, cfg.leetcode_user), github.fetch_history(http, cfg.github_user))
        return None
    if name == "tracker_sync":
        if cfg.private_dir:
            out = Path(cfg.output_dir or cfg.private_dir)
            tracker.sync_csv(conn, Path(cfg.private_dir) / "tracker" / "applications.csv", out / "tracker" / "applications.csv")
        return None
    if name == "digest":
        if not digest.is_fresh(cfg.private_dir, today):
            return None                                       # the scout has not written today's yet: send nothing stale
        return digest.build_digest(conn, cfg.private_dir, today)
    if name == "deadline_alert":
        return research.deadline_alerts(deadlines.upcoming(conn, today, days=8), today)
    if name == "page_watch":
        news = research.watch(conn, http, today)
        return "Changes on pages you are tracking:\n" + "\n".join(f"- {n}" for n in news) if news else None
    if name == "morning_card":
        return planner.morning_card(conn, today)
    if name == "checkin":
        return nudges.night_check(conn, today, leetcode.fetch_stats(http, cfg.leetcode_user, now),
                                  github.fetch_stats(http, cfg.github_user, now), handlers.sheet_link(cfg.private_dir))
    if name in ("streak_nudge", "streak_last_call"):
        lc = leetcode.fetch_stats(http, cfg.leetcode_user, now)
        gh = github.fetch_stats(http, cfg.github_user, now)
        return nudges.streak_hint(conn, today, lc, gh)
    if name == "scorecard":
        lc = leetcode.fetch_stats(http, cfg.leetcode_user, now)
        return scorecard.build(conn, today, lc.solved_total if lc else None, scorecard.outreach_sent(Path(cfg.private_dir)))
    if name == "calendar_refresh":
        calendar_view.write(conn, Path(cfg.output_dir or cfg.private_dir) / "calendar" / "live_calendar.html", today,
                            private_dir=cfg.private_dir)
        return None                                       # silent: just keep the page fresh
    if name == "mentor":
        lc = leetcode.fetch_stats(http, cfg.leetcode_user, now)
        return mentor.weekly_note(conn, today, lc.solved_total if lc else None, scorecard.outreach_sent(Path(cfg.private_dir)))
    private = Path(cfg.private_dir)
    if name == "linkedin_draft":
        try:
            data = facts_mod.load(private / "facts" / "facts.json")
        except facts_mod.FactError:
            return None                                   # no facts file yet: nothing honest to write
        return linkedin.job(conn, app.model, data, private / "linkedin" / "schedule.json",
                            Path(cfg.output_dir or cfg.private_dir) / "linkedin" / "drafts", today)
    fn = BUILDERS.get(name)
    return fn(conn, http, cfg, now, today) if fn else None


def tick(app, sender, http, cfg, clock) -> list:
    """Queue every due job, then let the outbox send what the rules allow. Returns the job names handled."""
    now = clock.now()
    local = clk.local_now(clock, cfg.timezone)
    uistate.sync_tasks_from_state(app.conn)
    handled = []
    focus = db.focus_active(app.conn, now)
    for name in scheduler.due_jobs(local, scheduler.load_done(app.conn, db)):
        if name not in BUILT_IN and name not in BUILDERS:
            continue
        if focus and name not in QUIET_JOBS and name not in FOCUS_ALLOWED:
            scheduler.mark_done(app.conn, db, name, local)        # focus mode: skipped, not queued for later
            continue
        if name == "digest" and not digest.is_fresh(cfg.private_dir, local.date()):
            continue                                              # the scout is late: not done yet, look again later
        try:
            text = build_job_text(name, app.conn, http, cfg, now, local.date(), app)
        except Exception as exc:                                  # one broken job must not stop the others
            print(f"warning: job {name} failed ({type(exc).__name__})", file=sys.stderr)
            text = None
        if text:
            outbox.enqueue(app.conn, app.owner, text, "proactive", now=now)
        scheduler.mark_done(app.conn, db, name, local)
        handled.append(name)
    queue_new_drafts(app, now)
    read_new_mail(app, now)
    update_sheet(app, http, now)
    cap = cfg.daily_proactive_cap
    if local.date() <= mentor.EXAMS_END:
        cap = min(cap, EXAM_WEEK_CAP)                             # exam mode: about five a day at most
    outbox.flush(app.conn, sender, now, tz_name=cfg.timezone, quiet_start=cfg.quiet_start, quiet_end=cfg.quiet_end,
                 daily_proactive_cap=cap, window_required=False)
    return handled


DRAFT_CHECK_MINUTES = 10
MAIL_CHECK_MINUTES = 15


def queue_new_drafts(app, now) -> None:
    """Every few minutes: pick up drafts the scout wrote, save mail into Gmail, add the check tasks."""
    last = db.get_setting(app.conn, "last_draft_check", "")
    if last and (now - datetime.fromisoformat(last)).total_seconds() < DRAFT_CHECK_MINUTES * 60:
        return
    db.set_setting(app.conn, "last_draft_check", now.isoformat())
    try:
        found = handlers.add_found(app, now)
        if found and not db.focus_active(app.conn, now):
            names = "; ".join(n[:60] for n in found[:5]) + (f" and {len(found) - 5} more" if len(found) > 5 else "")
            outbox.enqueue(app.conn, app.owner, f"Added to your tracker and sheet: {names}.", "proactive", now=now)
        stuck = handlers.write_due_mails(app, now)
        new = handlers.sync_drafts(app, now)
    except Exception as exc:                                  # a bad file must not stop the bot
        print(f"warning: drafts check failed ({type(exc).__name__})", file=sys.stderr)
        return
    if new and not db.focus_active(app.conn, now):
        outbox.enqueue(app.conn, app.owner, f"{len(new)} draft{'s' if len(new) != 1 else ''} to check. I added "
                       "'check and send' tasks to your plan. Send 'drafts' to see them.", "proactive", now=now)
    if stuck and not db.focus_active(app.conn, now):
        outbox.enqueue(app.conn, app.owner, f"{', '.join(stuck)} needs a mail but publishes no address. "
                       "Find it on their official page, then send 'mail <name>'.", "proactive", now=now)


def read_new_mail(app, now) -> None:
    """Every few minutes: replies, interviews, deadlines and rejections become tracker changes and tasks."""
    last = db.get_setting(app.conn, "last_mail_check", "")
    if app.fetch_mail is None or (last and (now - datetime.fromisoformat(last)).total_seconds() < MAIL_CHECK_MINUTES * 60):
        return
    db.set_setting(app.conn, "last_mail_check", now.isoformat())
    try:
        lines = handlers.check_inbox(app, now)
    except Exception as exc:                                  # a bad mail or a dead network must not stop the bot
        print(f"warning: mail check failed ({type(exc).__name__})", file=sys.stderr)
        return
    if lines:
        outbox.enqueue(app.conn, app.owner, "From your mail:\n" + "\n".join(lines), "proactive", now=now)


def update_sheet(app, http, now) -> None:
    """At most once a minute, so a Sheet that refuses is not asked again on every loop."""
    last = db.get_setting(app.conn, "last_sheet_try", "")
    if not app.sheet_url or (last and (now - datetime.fromisoformat(last)).total_seconds() < 60):
        return
    db.set_setting(app.conn, "last_sheet_try", now.isoformat())
    try:
        sheet.push(app.conn, http, app.sheet_url)
    except Exception as exc:
        print(f"warning: sheet update failed ({type(exc).__name__})", file=sys.stderr)


def send_attachments(app, sender) -> None:
    """Send any files a command produced (the calendar page). A failure is dropped quietly: the text reply already went."""
    files, app.attachments = app.attachments, []
    if not hasattr(sender, "send_document"):
        return
    for filename, content, caption in files:
        try:
            sender.send_document(filename, content, caption)
        except Exception as exc:
            print(f"warning: could not send {filename} ({type(exc).__name__})", file=sys.stderr)


def pull_notes(private_dir, run=None) -> bool:
    """On a server: bring in what the scout and you pushed to the notes repo. Fast-forward only, so it never
    rewrites anything; returns True if git ran cleanly."""
    import subprocess
    run = run or subprocess.run
    root = Path(private_dir)
    while root != root.parent and not (root / ".git").exists():
        root = root.parent                              # the private folder sits inside the notes repo
    if not (root / ".git").exists():
        return False
    try:
        result = run(["git", "-C", str(root), "pull", "--ff-only", "--quiet"], capture_output=True, timeout=90)
        return result.returncode == 0
    except Exception:
        return False


def poll_once(app, sender, http, cfg, clock, wait: int = 25) -> int:
    """Fetch new messages and answer the owner's. Anyone else is ignored and never stored."""
    offset = db.get_setting(app.conn, "tg_offset")
    ok, updates = telegram.get_updates(http, cfg.telegram_bot_token, int(offset) if offset else None, wait)
    if not ok:
        return 0
    answered = 0
    for update_id, chat_id, text in updates:
        db.set_setting(app.conn, "tg_offset", str(update_id + 1))      # advance first: never answer twice
        if chat_id != cfg.telegram_owner_chat_id or not text:
            continue
        step(app, sender, clock, text, channel="telegram", window_required=False,
             tz_name=cfg.timezone, quiet_start=cfg.quiet_start, quiet_end=cfg.quiet_end)
        send_attachments(app, sender)
        answered += 1
    return answered


def bootstrap(app, cfg) -> list:
    """First run: load her plan and tracker from the private folder if they are there and not loaded yet."""
    notes = []
    private = Path(cfg.private_dir)
    plan, settings = private / "calendar" / "plan_data.json", private / "calendar" / "plan_settings.json"
    seed = private / "calendar" / "state_export.json"
    if not uistate.snapshot(app.conn) and seed.is_file():            # a brand new server: start from the laptop's saved ticks and notes
        n = uistate.import_export_file(app.conn, seed)
        if n:
            notes.append(f"calendar state loaded from the notes repo ({n} items)")
    original = private / "calendar" / "original_schedule.json"
    if original.is_file() and db.get_setting(app.conn, "plan_origin") != "original":
        import json as _json
        items = _json.loads(settings.read_text(encoding="utf-8")).get("items", []) if settings.is_file() else []
        counts = planner.import_original(app.conn, _json.loads(original.read_text(encoding="utf-8")), items)
        notes.append(f"original 90-day plan imported ({counts['dsa']} LeetCode, {counts['gate']} GATE, {counts['youtube']} YouTube, {counts['college']} college items)")
        plan = Path("/nonexistent")                     # the older import below must not run on top of it
    needs = db.get_setting(app.conn, "plan_imported") != "1"
    outdated = not needs and db.get_setting(app.conn, "plan_schema") != str(db.SCHEMA_VERSION)   # imported before links and progress were stored
    if (needs or outdated) and plan.is_file() and settings.is_file():
        counts = planner.import_from_files(app.conn, plan, settings, force=outdated)
        notes.append(f"plan imported ({counts['dsa']} LeetCode, {counts['gate']} GATE, {counts['youtube']} YouTube items)")
    csv_path = private / "tracker" / "applications.csv"
    if not tracker.list_apps(app.conn) and csv_path.is_file():
        result = tracker.import_csv(app.conn, csv_path)
        notes.append(f"tracker imported ({result['added']} rows)")
    return notes
