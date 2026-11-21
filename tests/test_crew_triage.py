"""The CrewAI triage, tested with a stand-in crew (no CrewAI install, no network, no key)."""
import json
import os
import unittest
from unittest import mock

from ca import crew_triage as ct
from ca import triage
from ca.llm import FakeModel


def crew_says(decision="APPLY", reason="Open and fits.", draft="Hello, I am a third-year student.", **facts):
    scout = {"organisation": "ISRO URSC", "role": "Intern", "location": "Bengaluru", "deadline": "2026-12-15"}
    scout.update(facts)
    out = {"scout": json.dumps(scout), "analyst": json.dumps({"decision": decision, "reason": reason}), "draft": draft}
    return lambda text, today: out


class CrewTriageTests(unittest.TestCase):
    def test_a_good_post_gives_the_same_kind_of_verdict_as_plain_triage_plus_a_note(self):
        verdict, note = ct.crew_triage(crew_says(), "ISRO URSC internship, apply by 15 Dec https://isro.gov.in/x", "2026-11-21")
        self.assertEqual((verdict.decision, verdict.organisation, verdict.deadline), ("APPLY", "ISRO URSC", "2026-12-15"))
        self.assertEqual(verdict.link, "https://isro.gov.in/x")
        self.assertTrue(note.startswith("Hello"))

    def test_the_fixed_rules_run_first_and_the_crew_is_never_called(self):
        called = []
        verdict, note = ct.crew_triage(lambda t, d: called.append(1), "Registration fee of Rs. 999 to confirm your seat.")
        self.assertEqual((verdict.decision, verdict.by_rule, note), ("SKIP", True, ""))
        self.assertEqual(called, [])

    def test_a_crew_that_fails_becomes_maybe_not_a_made_up_verdict(self):
        def boom(text, today):
            raise RuntimeError("model overloaded")

        verdict, note = ct.crew_triage(boom, "A research internship at IISc.")
        self.assertEqual((verdict.decision, note), ("MAYBE", ""))
        self.assertIn("did not judge it", verdict.reason)

    def test_a_decision_outside_the_four_words_becomes_maybe(self):
        verdict, _ = ct.crew_triage(crew_says(decision="DEFINITELY"), "Some post")
        self.assertEqual(verdict.decision, "MAYBE")

    def test_garbage_from_the_analyst_becomes_maybe(self):
        verdict, _ = ct.crew_triage(lambda t, d: {"scout": "{}", "analyst": "no idea", "draft": ""}, "Some post")
        self.assertEqual(verdict.decision, "MAYBE")

    def test_a_bad_deadline_format_is_dropped(self):
        verdict, _ = ct.crew_triage(crew_says(deadline="next Friday"), "Some post")
        self.assertEqual(verdict.deadline, "")

    def test_only_apply_gets_a_note(self):
        _, note = ct.crew_triage(crew_says(decision="WATCH"), "Some post")
        self.assertEqual(note, "")
        _, note = ct.crew_triage(crew_says(draft="NONE"), "Some post")
        self.assertEqual(note, "")


class FlagTests(unittest.TestCase):
    def test_without_the_flag_the_normal_triage_runs_unchanged(self):
        model = FakeModel([json.dumps({"decision": "APPLY", "reason": "fits", "organisation": "X", "role": "Y", "location": "", "deadline": ""})])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ct.CREW_FLAG, None)
            verdict = ct.triage_for_command(model, "Internship at X", "2026-11-21", runner=lambda t, d: self.fail("crew must not run"))
        self.assertEqual(verdict, triage.triage(FakeModel([json.dumps({"decision": "APPLY", "reason": "fits", "organisation": "X", "role": "Y", "location": "", "deadline": ""})]), "Internship at X", "2026-11-21"))
        self.assertEqual(len(model.prompts), 1)

    def test_with_the_flag_the_crew_runs_and_the_plain_model_is_not_asked(self):
        model = FakeModel([])
        with mock.patch.dict(os.environ, {ct.CREW_FLAG: "1"}):
            verdict = ct.triage_for_command(model, "ISRO internship", "2026-11-21", runner=crew_says())
        self.assertEqual(verdict.decision, "APPLY")
        self.assertEqual(model.prompts, [])

    def test_a_broken_crew_setup_falls_back_to_the_normal_triage(self):
        model = FakeModel([json.dumps({"decision": "WATCH", "reason": "not open yet", "organisation": "X", "role": "", "location": "", "deadline": ""})])
        with mock.patch.dict(os.environ, {ct.CREW_FLAG: "1"}):
            with mock.patch.object(ct, "build_runner", side_effect=ImportError("no crewai")):
                verdict = ct.triage_for_command(model, "Internship at X", "2026-11-21")
        self.assertEqual(verdict.decision, "WATCH")


if __name__ == "__main__":
    unittest.main()
