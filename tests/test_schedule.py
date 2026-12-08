"""The study plan kept in a Google Sheet: read from it, write ticks and moves back, never lose either."""
import json
import unittest
from datetime import date, datetime, timedelta, timezone

from ca import db, planner, runtime, schedule, uistate
from ca.chat import build_app, step
from ca.clock import FakeClock, IST
from ca.senders import FakeSender
from tests.test_telegram_runtime import OWNER

URL = "https://script.google.com/macros/s/fake/exec"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=IST).astimezone(timezone.utc)
TODAY, TOMORROW = "2026-12-09", "2026-12-10"


def row(key, title, kind, day=TODAY, done=False, info=""):
    return {"key": key, "title": title, "type": kind, "date": day, "done": done, "info": info, "skipped": False}


class Sheet:
    """Stands in for the Sheet's script."""

    def __init__(self, rows):
        self.rows, self.writes, self.status = {r["key"]: r for r in rows}, [], 200

    def request(self, method, url, headers=None, body=None, timeout=30):
        if url != URL or self.status != 200:
            return self.status, ""
        if body["action"] == "read":
            return 200, json.dumps({"ok": True, "url": "https://docs.google.com/spreadsheets/d/fake", "rows": list(self.rows.values()),
                                    "videos": {"NLP playlist": "https://youtu.be/x"}})
        self.writes.append(body["changes"])
        for change in body["changes"]:
            self.rows[change["key"]].update({k: v for k, v in change.items() if k != "key"})
        return 200, json.dumps({"ok": True})


class ScheduleSheet(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        self.sheet = Sheet([row("a", "66. Plus One", "DSA"), row("b", "NLP playlist: videos 1-4", "YouTube"),
                            row("c", "LA: M2 Lec 13", "GATE", info="125"), row("d", "buy a notebook", "Misc"),
                            row("e", "DAA FAT", "Event")])
        self.app = build_app(self.conn, owner=OWNER)
        self.app.http = self.sheet
        self.app.schedule_url = URL
        self.clock = FakeClock(NOW)

    def say(self, text):
        self.clock.advance(minutes=1)
        return step(self.app, FakeSender(), self.clock, text)

    def sync(self):
        return schedule.sync(self.conn, self.sheet, URL, NOW)

    def task(self, key):
        for t in self.conn.execute("SELECT * FROM tasks WHERE source = 'plan'"):
            if json.loads(t["meta"])["key"] == key:
                return t

    def test_the_sheet_is_the_plan(self):
        self.assertTrue(self.sync())
        self.assertEqual(self.task("a")["title"], "LeetCode 66. Plus One")
        self.assertEqual(json.loads(self.task("a")["meta"])["link"], "https://leetcode.com/problems/plus-one/")
        self.assertEqual(json.loads(self.task("b")["meta"])["links"], [["NLP playlist", "https://youtu.be/x"]])
        self.assertEqual((self.task("c")["minutes"], self.task("d")["kind"]), (125, "misc"))
        self.assertEqual([e["title"] for e in planner.events_on(self.conn, date.fromisoformat(TODAY))], ["DAA FAT"])
        self.assertEqual(self.sheet.writes, [])

    def test_old_plan_tasks_are_replaced_and_old_page_ticks_cannot_undo_the_sheet(self):
        self.conn.execute("INSERT INTO tasks (title, kind, planned_date, source, created_at, meta) VALUES "
                          "('old','dsa',?,'plan','x','{\"key\": \"1\"}')", (TODAY,))
        self.sheet.rows["a"]["done"] = True
        self.sync()
        self.assertIsNone(self.task("1"))
        uistate.sync_tasks_from_state(self.conn)
        self.assertEqual(self.task("a")["status"], "done")

    def test_a_tick_in_the_sheet_reaches_the_bot(self):
        self.sync()
        self.sheet.rows["a"]["done"] = True
        self.sync()
        self.assertEqual(self.task("a")["status"], "done")
        self.assertEqual(self.sheet.writes, [])

    def test_done_in_chat_is_written_to_the_sheet_and_undo_takes_it_back(self):
        self.say("today")
        self.say("done LeetCode 66")
        self.assertTrue(self.sheet.rows["a"]["done"])
        self.say("undo")
        self.assertFalse(self.sheet.rows["a"]["done"])
        self.assertEqual(self.task("a")["status"], "todo")

    def test_moving_and_skipping_are_written(self):
        self.say("today")
        self.say("push LeetCode 66 to tomorrow")
        self.assertEqual(self.sheet.rows["a"]["date"], TOMORROW)
        self.say("skip buy a notebook")
        self.assertTrue(self.sheet.rows["d"]["skipped"])
        self.sync()
        self.assertEqual((self.task("a")["planned_date"], self.task("d")["status"]), (TOMORROW, "skipped"))

    def test_offline_changes_are_written_later(self):
        self.say("today")
        self.sheet.status = 0
        self.say("done LeetCode 66")
        self.assertFalse(self.sheet.rows["a"]["done"])
        self.sheet.status = 200
        self.assertTrue(self.sync())
        self.assertTrue(self.sheet.rows["a"]["done"])
        self.assertEqual(self.task("a")["status"], "done")

    def test_removed_rows_go_and_a_new_row_arrives(self):
        self.sync()
        del self.sheet.rows["d"]
        self.sheet.rows["n"] = row("n", "call home", "Misc")
        self.sync()
        self.assertIsNone(self.task("d"))
        self.assertEqual(self.task("n")["title"], "call home")

    def test_an_empty_or_broken_answer_changes_nothing(self):
        self.sync()
        self.sheet.rows = {}
        self.assertFalse(self.sync())
        self.assertIsNotNone(self.task("a"))
        self.sheet.status = 403
        self.assertFalse(self.sync())
        self.assertEqual(db.get_setting(self.conn, "schedule_failed"), "1")

    def test_calendar_gives_the_sheet_and_no_file(self):
        reply = self.say("calendar")
        self.assertIn("docs.google.com/spreadsheets/d/fake", reply)
        self.assertEqual(self.app.attachments, [])

    def test_startup_does_not_load_the_old_page(self):
        class Cfg:
            private_dir = "."
        runtime.bootstrap(self.app, Cfg())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks WHERE source = 'plan'").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
