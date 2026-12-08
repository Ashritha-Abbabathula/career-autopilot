import json
import tempfile
import types
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from ca import approvals, contacts, dates, db, drafts, gmail_drafts, planner, router
from ca.http import FakeHttp
from ca.llm import FakeModel, ModelError

TODAY = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def fresh_db():
    conn = db.connect(":memory:")
    db.init_schema(conn)
    return conn


class DayQuestionTests(unittest.TestCase):
    def test_days_are_understood(self):
        for text, expected in (("what work do i have on the 10th", date(2026, 12, 10)), ("plan for 12 dec", date(2026, 12, 12)),
                               ("tasks on jan 5", date(2027, 1, 5)), ("what about the 3rd", date(2027, 1, 3)),
                               ("tomorrow", date(2026, 12, 9)), ("schedule on 15", date(2026, 12, 15))):
            self.assertEqual(dates.find_day(text, TODAY), expected, text)

    def test_questions_go_to_the_day_view_and_changes_do_not(self):
        self.assertEqual(router.parse("what work do i have on the 10th").kind, "day")
        self.assertEqual(router.parse("friday").kind, "day")
        self.assertEqual(router.parse("today").kind, "today")
        self.assertEqual(router.parse("what do i have this week").kind, "week")
        self.assertEqual(router.parse("push dsa to friday").kind, "push")
        self.assertEqual(router.parse("move my work from the 10th").kind, "free_text")

    def test_other_new_commands(self):
        for text in ("sheet", "send me the google sheet", "link of the sheet"):
            self.assertEqual(router.parse(text).kind, "sheet", text)
        for text in ("drafts", "show my mail drafts", "linkedin drafts"):
            self.assertEqual(router.parse(text).kind, "drafts", text)
        self.assertEqual(router.parse("write a mail for ISRO").args["what"], "ISRO")
        self.assertEqual(router.parse("mail 3").kind, "mail")
        self.assertEqual(router.parse("sent 4").number, 4)


class ContactTests(unittest.TestCase):
    def test_only_a_published_address_on_the_organisations_own_domain(self):
        page = "<p>Write to training [at] istrac [dot] gov [dot] in</p> <img src='a@2x.png'> admin@othersite.com"
        self.assertEqual(contacts.published_email(FakeHttp().add(200, page), "https://www.istrac.gov.in/x"),
                         "training@istrac.gov.in")
        self.assertIsNone(contacts.published_email(FakeHttp().add(200, "mail me: a@othersite.com"), "https://acme.ai/careers"))

    def test_social_sites_are_never_read(self):
        http = FakeHttp().add(200, "a@linkedin.com")
        self.assertIsNone(contacts.published_email(http, "https://www.linkedin.com/in/someone"))
        self.assertEqual(http.calls, [])


class FakeImap:
    def __init__(self):
        self.appended = []

    def login(self, user, password):
        self.password = password

    def list(self):
        return "OK", [b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"']

    def append(self, folder, flags, when, message):
        self.appended.append((folder, flags, message))
        return "OK", []

    def logout(self):
        pass


class GmailTests(unittest.TestCase):
    def test_saves_a_draft_with_the_recipient_and_cannot_send(self):
        imap = FakeImap()
        msg = gmail_drafts.build_message("me@example.com", "prof@uni.ac.in", "Hello", "Body")
        gmail_drafts.save_draft("me@example.com", "abcd efgh", msg, connect=lambda: imap)
        folder, flags, raw = imap.appended[0]
        self.assertEqual((folder, flags, imap.password), ('"[Gmail]/Drafts"', "(\\Draft)", "abcdefgh"))
        self.assertIn(b"To: prof@uni.ac.in", raw)
        self.assertNotIn("smtplib", Path(gmail_drafts.__file__).read_text(encoding="utf-8"))


class SyncTests(unittest.TestCase):
    def folders(self, tmp, count=3):
        mail, posts = Path(tmp) / "mail", Path(tmp) / "posts"
        mail.mkdir()
        posts.mkdir()
        for i in range(count):
            (mail / f"startup-co{i}-careers.md").write_text(
                f"# DRAFT: not sent. For owner approval.\nTo: hello@co{i}.ai (published)\nSubject: Enquiry {i}\n\nHello,\nBody {i}.\n\n---\nCheck it.\n",
                encoding="utf-8")
        (mail / "2026-12-08_prof.md").write_text(
            "# DRAFT (not sent). Prof. A, IISc\nStatus: waiting. address a.b at iisc.ac.in.\n\n**Subject:** Research\n\nDear Prof,\n", encoding="utf-8")
        (posts / "2026-12-08-my-project.txt").write_text("A post about my project.", encoding="utf-8")
        return [mail], [posts]

    def test_drafts_are_queued_once_with_check_tasks_spread_over_days(self):
        conn = fresh_db()
        with tempfile.TemporaryDirectory() as tmp:
            mail, posts = self.folders(tmp)
            self.assertEqual(len(drafts.sync(conn, mail, posts, TODAY, now=NOW)), 5)
            self.assertEqual(drafts.sync(conn, mail, posts, TODAY, now=NOW), [])
        titles = [t["title"] for t in planner.tasks_on(conn, TODAY)]
        self.assertEqual(sum(t.startswith("Check and send mail") for t in titles), drafts.PER_DAY)
        self.assertTrue(any(t.startswith("Check and post on LinkedIn: My Project") for t in titles))
        payloads = [json.loads(r["payload"]) for r in approvals.pending(conn)]
        self.assertIn("a.b@iisc.ac.in", [p.get("to") for p in payloads])
        self.assertIn("linkedin.com/feed/?shareActive=true&text=A%20post", drafts.show_text(approvals.pending(conn)[-1]))
        drafts.sync(conn, [], [], date(2026, 12, 20), now=NOW)
        self.assertEqual(planner.tasks_on(conn, date(2026, 12, 20)), [])     # unfinished checks are not moved

    def test_mail_goes_into_gmail_when_set_up_and_only_once(self):
        conn, saved = fresh_db(), []
        gmail = drafts.Gmail("me@example.com", "pw", save=lambda a, p, m: saved.append(m["To"]))
        with tempfile.TemporaryDirectory() as tmp:
            mail, posts = self.folders(tmp, count=1)
            drafts.sync(conn, mail, posts, TODAY, gmail, now=NOW)
            drafts.sync(conn, mail, posts, TODAY, gmail, now=NOW)
        self.assertEqual(sorted(saved), ["a.b@iisc.ac.in", "hello@co0.ai"])
        self.assertIn("in your Gmail drafts", drafts.show_text(approvals.pending(conn)[0]))


class ComposeTests(unittest.TestCase):
    row = {"id": 3, "organisation": "ISRO ISTRAC", "role_or_programme": "Student trainee", "location": "Bengaluru",
           "contact": "", "source_link": "https://www.istrac.gov.in/x", "match_note": "space"}
    data = {"facts": {"edu_vit": {"text": "VIT Chennai: B.Tech", "verified": True},
                      "pf1": {"text": "Built an assistant for farmers", "verified": True}}}

    def test_personalised_mail_with_the_published_address(self):
        body = "Dear ISTRAC team,\n" + "I am writing about the student trainee programme. " * 6
        model = FakeModel([json.dumps({"subject": "Trainee 2027", "body": body})])
        http = FakeHttp().add(200, "hr@istrac.gov.in")
        with tempfile.TemporaryDirectory() as tmp:
            mail = drafts.parse_mail(drafts.compose(model, http, self.row, self.data, tmp, TODAY).read_text(encoding="utf-8"))
        self.assertEqual((mail["to"], mail["subject"], mail["title"]), ("hr@istrac.gov.in", "Trainee 2027", "ISRO ISTRAC"))

    def test_plain_version_and_no_invented_address_when_model_and_page_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = drafts.compose(FakeModel([ModelError("down"), ModelError("down")]), FakeHttp(), self.row, self.data, tmp, TODAY)
            mail = drafts.parse_mail(path.read_text(encoding="utf-8"))
        self.assertEqual(mail["to"], "")
        self.assertIn("Student trainee", mail["body"])

    def test_the_fallback_picks_the_project_that_fits(self):
        data = {"facts": {k: {"text": k, "verified": True} for k in ("pf1", "kit1", "hel1", "bs1")}}
        self.assertEqual(drafts.best_fact(data, "ISRO ISTRAC trainee"), "hel1")
        self.assertEqual(drafts.best_fact(data, "Cosine Robots intern"), "kit1")
        self.assertEqual(drafts.best_fact(data, "AI intern"), "pf1")

    def test_private_notes_never_reach_the_model(self):
        model = FakeModel([ModelError("down"), ModelError("down")])
        with tempfile.TemporaryDirectory() as tmp:
            drafts.compose(model, FakeHttp(), dict(self.row, match_note="SECRET NOTE"), self.data, tmp, TODAY)
        self.assertNotIn("SECRET NOTE", model.prompts[0])




class ReadyToSendTests(unittest.TestCase):
    ROW = {"id": 7, "organisation": "Acme Robotics", "role_or_programme": "Robotics intern", "location": "Bengaluru",
           "source_link": "https://acme.example.in/careers", "contact": "", "method": "", "decision": "APPLY",
           "date_applied": "", "status": "not started", "deadline": "unknown", "match_note": ""}

    def test_a_page_that_asks_for_a_cv_by_mail_needs_one(self):
        http = FakeHttp().add(200, "<p>Send your CV to careers@acme.example.in</p>")
        self.assertTrue(drafts.wants_mail(self.ROW, http, TODAY))

    def test_portal_applications_and_closed_ones_do_not(self):
        self.assertFalse(drafts.wants_mail(self.ROW, FakeHttp().add(200, "Apply on our portal."), TODAY))
        self.assertFalse(drafts.wants_mail(dict(self.ROW, method="owner emails", deadline="2000-01-01"), None, TODAY))
        self.assertFalse(drafts.wants_mail(dict(self.ROW, method="owner emails", decision="WATCH"), None, TODAY))
        self.assertTrue(drafts.wants_mail(dict(self.ROW, method="owner emails"), None, TODAY))

    def test_blanks_and_invented_numbers_are_refused(self):
        good = "I built a tool. " * 20
        self.assertTrue(drafts._sound(good, "facts"))
        self.assertFalse(drafts._sound(good + "[WRITE ONE SENTENCE]", "facts"))
        self.assertFalse(drafts._sound(good + "It reached 99% accuracy.", "facts say 77"))

    def test_an_unfinished_draft_is_not_put_into_gmail(self):
        self.assertTrue(drafts.PLACEHOLDER.search("x [WRITE ONE SENTENCE OF YOUR OWN] y"))
        self.assertFalse(drafts.PLACEHOLDER.search("a finished mail [1]"))

    def test_robotics_mails_are_marked_for_the_robotics_resume(self):
        text = "# DRAFT: Prof. A\nTo: a@b.ac.in\nSubject: aerial pick and place\n\nHello\n"
        self.assertEqual(drafts.parse_mail(text)["resume"], "robotics")
        other = "# DRAFT: Prof. B\nTo: a@b.ac.in\nSubject: tokenization\n\nHello\n"
        self.assertEqual(drafts.parse_mail(other)["resume"], "general")




class TailorTests(unittest.TestCase):
    def test_a_resume_is_made_for_the_mail_and_attached(self):
        from ca.tailor import Tailor

        def run(args, **kw):
            Path(args[args.index("--out") + 1]).write_bytes(b"%PDF-1.4 tailored")
            self.assertIn("aerial", Path(args[args.index("--for") + 1]).read_text(encoding="utf-8"))
            return types.SimpleNamespace(returncode=0, stdout="saved x\nfocus: robotics | projects: a\n")

        saved = []
        with tempfile.TemporaryDirectory() as tmp:
            builder = Path(tmp) / "build.py"
            builder.write_text("", encoding="utf-8")
            gmail = drafts.Gmail("a@b.in", "pw", tailor=Tailor(builder, tmp, "Me_Resume.pdf", run=run),
                                 save=lambda a, p, message: saved.append(message))
            focus = gmail.put({"target_id": "x.md", "title": "Prof. A", "subject": "aerial robots", "body": "Hi", "to": ""})
        self.assertEqual(focus, "robotics")
        self.assertEqual([a.get_filename() for a in saved[0].iter_attachments()], ["Me_Resume.pdf"])

    def test_without_a_builder_the_general_resume_is_used(self):
        from ca.tailor import Tailor
        self.assertIsNone(Tailor("missing.py", "nowhere").make({"subject": "x"}))


if __name__ == "__main__":
    unittest.main()
