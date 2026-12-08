import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from ca import db, deadlines, handlers, inbox, research, router, sheet, tracker
from ca.app import App
from ca.http import FakeHttp
from ca.llm import FakeModel

TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)


def mail(subject, text, address="hr@acmerobotics.in", name="Acme", uid=1, bulk=False):
    return inbox.Mail(uid, name, address, subject, text, TODAY, bulk)


class Rows(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        db.init_schema(self.conn)
        self.id = tracker.add(self.conn, "Acme Robotics", "Intern", status="applied", date_applied="2026-12-01")

    def read(self, m, written=None):
        return inbox.read(m, tracker.list_apps(self.conn), written or {}, TODAY)


class ReadingTests(Rows):
    def test_a_rejection_is_matched_to_its_row(self):
        found = self.read(mail("Your application", "Unfortunately we will not be moving forward."))
        self.assertEqual((found.kind, found.row_id), ("rejected", self.id))

    def test_a_rejection_that_matches_nothing_changes_nothing(self):
        self.assertIsNone(self.read(mail("Your application", "We regret to inform you.", "x@other.com", "Other")))

    def test_deadlines_and_interviews_carry_their_date(self):
        found = self.read(mail("Acme application", "Please upload your documents by 12 December."))
        self.assertEqual((found.kind, found.due), ("deadline", date(2026, 12, 12)))
        found = self.read(mail("Interview for your application", "Your interview is scheduled for 15 Dec."))
        self.assertEqual((found.kind, found.due), ("interview", date(2026, 12, 15)))

    def test_codes_newsletters_and_quoted_text_are_ignored(self):
        self.assertIsNone(self.read(mail("Your verification code", "Use it to finish your application.")))
        self.assertIsNone(self.read(mail("Internships for you", "Apply before 12 December", "a@alerts.com", "Alerts", bulk=True)))
        quoted = "Thanks.\n\nOn Tue, 8 Dec 2026 at 10:00, Me <me@x.in> wrote:\n> unfortunately I cannot join, no positions"
        self.assertEqual(self.read(mail("Re: enquiry", quoted, "prof@uni.ac.in"), {"prof@uni.ac.in": "Prof. A"}).kind, "reply")


class ActingTests(Rows):
    def app(self, mails):
        app = App(self.conn, "1")
        app.fetch_mail = lambda after, today: [m for m in mails if m.uid > after]
        return app

    def test_rejection_is_crossed_off_once_and_can_be_reopened(self):
        app = self.app([mail("Your application", "We regret to inform you.")])
        lines = handlers.check_inbox(app, NOW)
        self.assertIn("crossed off", lines[0])
        self.assertEqual(tracker.get(self.conn, self.id)["status"], "rejected")
        self.assertEqual(handlers.check_inbox(app, NOW), [])
        handlers.reopen(app, router.parse(f"reopen {self.id}"), NOW)
        self.assertEqual(tracker.get(self.conn, self.id)["status"], "applied")

    def test_a_deadline_becomes_a_task_the_day_before(self):
        handlers.check_inbox(self.app([mail("Acme application", "Submit the form by 12 December.")]), NOW)
        task = self.conn.execute("SELECT * FROM tasks WHERE source = 'mail'").fetchone()
        self.assertEqual(task["planned_date"], "2026-12-11")
        self.assertEqual(tracker.get(self.conn, self.id)["next_action_date"], "2026-12-12")

    def test_check_mail_is_a_command(self):
        for text in ("check mail", "check my emails", "any new mails?"):
            self.assertEqual(router.parse(text).kind, "checkmail", text)


class SheetTests(Rows):
    URL = "https://script.google.com/macros/s/abc/exec"

    def test_rows_are_sent_only_when_something_changed(self):
        http = FakeHttp().add(200, "ok").add(200, "ok")
        self.assertTrue(sheet.push(self.conn, http, self.URL))
        self.assertFalse(sheet.push(self.conn, http, self.URL))
        tracker.update(self.conn, self.id, status="rejected")
        self.assertTrue(sheet.push(self.conn, http, self.URL))

    def test_nothing_is_sent_anywhere_else(self):
        http = FakeHttp()
        self.assertFalse(sheet.push(self.conn, http, "https://example.com/hook"))
        self.assertEqual(http.calls, [])




class FoundTests(Rows):
    def test_a_shared_word_does_not_make_two_organisations_the_same(self):
        tracker.add(self.conn, "Science Academies", "Summer Research Fellowship 2027")
        self.assertIsNone(tracker.find_similar(self.conn, "ETH Zurich, Computer Science", "Student Summer Research Fellowship"))

    CSV = ("id,date_found,name,organiser,location,deadline,link,decision,reasoning,status\n"
           "1,2026-12-01,Summer Fellowship,ETH,Zurich,2026-12-16,https://a.example,APPLY,fits,to decide\n"
           "2,2026-12-01,Old internship,DRDO,Delhi,2026-06-01 (closed),https://b.example,WATCH,x,watching\n"
           "3,2026-12-01,Skipped one,Foo,Pune,unknown,https://c.example,SKIP,x,\n")

    def test_only_open_relevant_finds_are_added_and_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "opportunities.csv"
            path.write_text(self.CSV, encoding="utf-8")
            self.assertEqual(tracker.add_found(self.conn, path, TODAY), ["Summer Fellowship"])
            self.assertEqual(tracker.add_found(self.conn, path, TODAY), [])
        self.assertEqual(len(tracker.list_apps(self.conn)), 2)




class AddLinkTests(Rows):
    PAGE = ("<h1>Robo Hack 2027</h1><p>Registrations open. The last date to apply is 20 December 2026.</p>" + "<p>details</p>" * 40)

    def test_a_link_is_researched_and_tracked_once(self):
        app = App(self.conn, "1", model=FakeModel(['{"organisation": "IIT X", "role": "Robo Hack", "deadline": "2027-01-05"}']),
                  http=FakeHttp().add(200, self.PAGE))
        cmd = router.parse("add https://hack.example.org/robo")
        self.assertEqual(cmd.kind, "addlink")
        text = handlers.addlink(app, cmd, NOW)
        self.assertIn("Deadline: 2026-12-20", text)          # the model's date is not on the page, so the page wins
        self.assertEqual(len(tracker.list_apps(self.conn)), 2)
        app.http = FakeHttp().add(200, self.PAGE)
        app.model = FakeModel(["{}"])
        self.assertIn("already tracking", handlers.addlink(app, cmd, NOW))

    def test_alerts_come_at_seven_three_one_and_zero_days(self):
        tracker.update(self.conn, self.id, status="not started", decision="APPLY", date_applied="",
                       deadline="2026-12-15 13:00 CET")
        items = deadlines.upcoming(self.conn, TODAY, days=8)
        self.assertIn("in 7 days", research.deadline_alerts(items, TODAY))
        self.assertIsNone(research.deadline_alerts(items, date(2026, 12, 10)))

    def test_a_page_that_closes_is_reported(self):
        tracker.update(self.conn, self.id, status="not started", decision="APPLY", date_applied="",
                       source_link="https://hack.example.org/robo")
        self.assertEqual(research.watch(self.conn, FakeHttp().add(200, self.PAGE), TODAY), [])
        closed = self.PAGE.replace("Registrations open.", "Registrations are now closed.")
        self.assertIn("closed", research.watch(self.conn, FakeHttp().add(200, closed), TODAY)[0])


if __name__ == "__main__":
    unittest.main()
