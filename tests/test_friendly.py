"""Buttons, numbered lists, undo of any change, backups and fault messages."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ca import approvals, backup, db, health, planner, runtime, telegram, tracker, ui
from ca.chat import build_app, step
from ca.clock import FakeClock, IST
from ca.http import FakeHttp
from ca.router import parse
from ca.senders import FakeSender
from ca.telegram import TelegramSender
from tests.test_planner import PLAN, SETTINGS
from tests.test_telegram_runtime import OWNER, TOKEN, cfg, updates

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=IST).astimezone(timezone.utc)
TODAY = date(2026, 11, 18)


def tap(update_id, data, chat=OWNER, sender_id=None, message_id=77):
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "data": data, "from": {"id": sender_id or chat},
        "message": {"message_id": message_id, "chat": {"id": chat}}}}


class Base(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        planner.import_plan(self.conn, PLAN, SETTINGS)
        self.app = build_app(self.conn, owner=OWNER)
        self.sender = FakeSender()
        self.clock = FakeClock(NOW)

    def say(self, text):
        return step(self.app, self.sender, self.clock, text)

    def press(self, *taps):
        http = FakeHttp().add(200, {"ok": True, "result": list(taps)})
        return runtime.poll_once(self.app, self.sender, http, cfg(), self.clock)

    def status_of(self, task_id):
        return self.conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()["status"]


class RoutingTests(unittest.TestCase):
    def test_keyboard_slash_menu_and_new_words(self):
        for text, kind in (("📋 Today", "today"), ("⏳ Pending", "remind"), ("❓ Help", "help"), ("/today", "today"),
                           ("/start", "help"), ("/pending@my_bot", "remind"), ("all tasks", "alltasks"),
                           ("start fresh", "startfresh"), ("restore 2", "restore"), ("are you ok", "status"),
                           ("history", "history"), ("backups", "backups"), ("reopen ISRO", "reopen")):
            self.assertEqual(parse(text).kind, kind, text)


class SendingTests(unittest.TestCase):
    def test_bold_is_formatted_and_everything_else_escaped(self):
        self.assertEqual(telegram.as_html("**A <b> & co** `done 1`"), "<b>A &lt;b&gt; &amp; co</b> <code>done 1</code>")

    def test_refused_formatting_is_resent_as_plain_words(self):
        http = FakeHttp().add(400, "bad entities").add(200, {"ok": True})
        TelegramSender(http, TOKEN, OWNER).send_text("x", "**hi**", buttons=[[("Yes", "#undo")]])
        self.assertEqual(http.calls[1]["body"]["text"], "hi")
        self.assertNotIn("parse_mode", http.calls[1]["body"])
        self.assertEqual(http.calls[1]["body"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "#undo")

    def test_plain_messages_keep_the_button_row(self):
        http = FakeHttp().add(200, {"ok": True})
        TelegramSender(http, TOKEN, OWNER).send_text("x", "hi")
        self.assertIn("keyboard", http.calls[0]["body"]["reply_markup"])


class TapTests(Base):
    def test_a_tick_rewrites_the_same_message_and_can_be_undone(self):
        self.say("today")
        first = planner.tasks_on(self.conn, TODAY)[0]["id"]
        self.assertEqual(tuple(self.sender.buttons[-1][0][0]), ("✅ 1", f"#tick {first} day 2026-11-18"))
        self.press(tap(1, f"#tick {first} day 2026-11-18"))
        message_id, text, buttons = self.sender.edits[-1]
        self.assertEqual(message_id, 77)
        self.assertIn("1. ✅", text)
        label, command = buttons[-1][0]
        self.assertTrue(command.startswith("#untick day 2026-11-18 "))
        self.press(tap(2, command))
        self.assertIn("1. ⬜", self.sender.edits[-1][1])
        self.assertEqual(self.status_of(first), "todo")

    def test_taps_from_anyone_else_do_nothing(self):
        first = planner.tasks_on(self.conn, TODAY)[0]["id"]
        self.press(tap(1, f"#tick {first} day 2026-11-18", chat="999"),
                   tap(2, f"#tick {first} day 2026-11-18", sender_id="999"))
        self.assertEqual(self.status_of(first), "todo")
        self.assertEqual((self.sender.sent, self.sender.edits, self.sender.taps), ([], [], []))

    def test_a_second_tap_says_so(self):
        first = planner.tasks_on(self.conn, TODAY)[0]["id"]
        self.press(tap(1, f"#tick {first} day 2026-11-18"), tap(2, f"#tick {first} day 2026-11-18"))
        self.assertEqual(self.sender.taps[-1][1], "Already ticked")


class NumberTests(Base):
    def test_a_number_means_the_item_on_the_list_just_shown(self):
        rows = planner.tasks_on(self.conn, TODAY)
        self.say("today")
        self.say("done 4")
        self.assertEqual(self.status_of(rows[3]["id"]), "done")
        self.say("skip 1")
        self.assertEqual(self.status_of(rows[0]["id"]), "skipped")

    def test_pending_is_paged_and_numbering_carries_on(self):
        self.clock = FakeClock(NOW + timedelta(days=4))
        total = len(planner.left_over(self.conn, TODAY + timedelta(days=4)))
        self.assertGreater(total, ui.PAGE)
        first = self.say("pending")
        self.assertIn("10. ", first)
        self.assertNotIn("11. ", first)
        self.assertIn("11. ", self.say("#more pending 10"))

    def test_typos_get_a_suggestion(self):
        self.assertIn("Did you mean **leetcode**", self.say("done leetcde"))
        self.assertIn("Did you mean **today**", self.say("tody"))

    def test_help_numbers_everything_once(self):
        text = self.say("help")
        total = sum(len(items) for _, items in ui.HELP_GROUPS)
        self.assertIn(f"{total}. ", text)
        self.assertLess(len(text), telegram.LIMIT)


class UndoTests(Base):
    def test_start_fresh_asks_first_and_undo_brings_everything_back(self):
        self.clock = FakeClock(NOW + timedelta(days=4))
        today = TODAY + timedelta(days=4)
        before = [r["id"] for r in planner.left_over(self.conn, today)]
        self.assertIn(str(len(before)), self.say("start fresh"))
        self.assertEqual(len(planner.left_over(self.conn, today)), len(before))
        self.say("#startfresh")
        self.assertEqual(planner.left_over(self.conn, today), [])
        self.say("undo")
        self.assertEqual([r["id"] for r in planner.left_over(self.conn, today)], before)

    def test_applied_is_undone(self):
        row = tracker.add(self.conn, "Example Labs", "ML Intern", decision="APPLY")
        before = dict(tracker.get(self.conn, row))
        self.say("applied Example Labs")
        self.assertIn("marked Example Labs as applied", self.say("history"))
        self.say("undo")
        self.assertEqual(dict(tracker.get(self.conn, row)), before)

    def test_a_skipped_draft_comes_back_with_its_task(self):
        number = approvals.create(self.conn, "email_draft", "Mail to Prof X")
        self.say(f"skip {number}")
        self.say("undo")
        self.assertEqual(approvals.get(self.conn, number)["status"], "pending")

    def test_an_added_link_is_marked_removed_not_deleted(self):
        self.say("add https://example.org/internship")
        row = tracker.list_apps(self.conn)[0]
        self.say("undo")
        self.assertEqual(tracker.get(self.conn, row["id"])["status"], "removed")
        self.assertIn("tracker is empty", tracker.summary_text(self.conn))
        self.say("add https://example.org/internship")
        self.assertEqual(tracker.get(self.conn, row["id"])["status"], "not started")

    def test_a_command_that_changes_nothing_offers_no_undo(self):
        self.say("done nothing-like-this")
        labels = [label for b in self.sender.buttons for row in b for label, _ in row]
        self.assertNotIn("↩️ Undo", labels)

    def test_an_old_undo_button_does_not_take_back_a_newer_change(self):
        self.say("done leetcode")
        old = self.sender.buttons[-1][-1][0][1]
        self.say("skip youtube")
        self.assertIn("older change", self.say(old))
        self.assertIn("Undone", self.say("undo"))

    def test_yesterdays_move_button_moves_nothing(self):
        before = len(planner.tasks_on(self.conn, TODAY, include_done=False))
        self.assertIn("earlier day", self.say("#pushall 2026-11-17"))
        self.assertEqual(len(planner.tasks_on(self.conn, TODAY, include_done=False)), before)

    def test_ticking_the_same_number_twice(self):
        self.say("today")
        self.say("done 1")
        self.assertIn("already ticked", self.say("done 1"))


class BackupTests(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app.private_dir = self.app.output_dir = self.tmp.name

    def rows(self):
        return [tuple(r) for r in self.conn.execute("SELECT * FROM tasks ORDER BY id")]

    def test_restore_asks_then_puts_every_row_back_and_keeps_a_safety_copy(self):
        self.assertIn("Saved a copy", self.say("backup"))
        before = self.rows()
        self.clock = FakeClock(NOW + timedelta(minutes=5))
        self.say("done leetcode")
        self.say("backups")
        self.assertIn("Go back to the copy", self.say("restore 1"))
        self.assertNotEqual(self.rows(), before)                           # nothing happens before the yes
        copy = backup.listing(self.tmp.name)[0]
        self.assertIn("Restored", self.say(f"#restore {copy.name}"))
        self.assertEqual(self.rows(), before)
        self.assertTrue(any("before-restore" in p.name for p in backup.listing(self.tmp.name)))

    def test_a_damaged_copy_changes_nothing(self):
        folder = backup.folder(self.tmp.name)
        folder.mkdir()
        (folder / "2026-11-17_090000.sqlite").write_bytes(b"not a database")
        before = self.rows()
        self.assertIn("nothing was changed", self.say("#restore 2026-11-17_090000.sqlite"))
        self.assertEqual(self.rows(), before)

    def test_old_copies_are_pruned(self):
        for back in range(90):
            backup.make(self.conn, self.tmp.name, datetime(2026, 11, 18, 9) - timedelta(days=back))
        days = [backup.day_of(p) for p in backup.listing(self.tmp.name)]
        self.assertEqual(days[:14], [TODAY - timedelta(days=n) for n in range(14)])
        self.assertLessEqual(len(days), backup.KEEP_DAYS + backup.KEEP_WEEKS)

    def test_one_backup_a_day_by_itself(self):
        local = datetime(2026, 11, 18, 9, tzinfo=IST)
        runtime.daily_upkeep(self.app, NOW, local)
        runtime.daily_upkeep(self.app, NOW, local)
        self.assertEqual(len(backup.listing(self.tmp.name)), 1)


class FaultTests(Base):
    def test_a_fault_is_told_once_and_again_only_after_it_recovered(self):
        told = [health.report(self.conn, "mail", False) for _ in range(6)]
        self.assertEqual(sum(1 for t in told if t), 1)
        self.assertIsNone(told[0])                                          # one blip is not news
        health.report(self.conn, "mail", True)
        self.assertEqual(sum(1 for _ in range(4) if health.report(self.conn, "mail", False)), 1)

    def test_status_names_what_is_not_connected(self):
        text = self.say("status")
        self.assertIn("**Gmail**: not connected", text)
        self.assertIn("1. ", text)


if __name__ == "__main__":
    unittest.main()
