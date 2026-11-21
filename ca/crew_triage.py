"""An optional CrewAI version of triage: three agents, behind a flag.

    CA_USE_CREW=1     -> the 'triage' command uses the crew below
    (not set)         -> the normal single-prompt triage in triage.py, exactly as before

The crew (CrewAI, run one after another):
    Scout    reads the post and pulls out organisation, role, location and deadline exactly as written.
    Analyst  decides APPLY, MAYBE, WATCH or SKIP from the scout's facts, for a third-year B.Tech AI & Robotics student.
    Drafter  for APPLY only: a short note she could adapt. It never invents facts about her.

What does NOT change (these are the project's rules, and the crew sits inside them):
    * The fixed rules run FIRST and can only say SKIP (fees, scam wording); then the crew is never called.
    * The result is the same validated Verdict as triage.py: a decision outside the four allowed words becomes MAYBE.
    * If the crew fails or answers nonsense the verdict is MAYBE with an honest note, never an invented decision.
    * The crew only returns text. Nothing is sent, posted or saved except through the usual approval step.

CrewAI is imported only when the crew is built, so the rest of Career Autopilot still needs just the standard library.
"""
from __future__ import annotations

import os
import re
from typing import Callable, Optional, Tuple

from . import triage as plain
from .llm import Model, extract_json
from .triage import URL, VALID, Verdict, rule_check

CREW_FLAG = "CA_USE_CREW"
Runner = Callable[[str, str], dict]   # (post text, today) -> {"scout": str, "analyst": str, "draft": str}


def crew_enabled() -> bool:
    return os.environ.get(CREW_FLAG, "") == "1"


SCOUT_TASK = """Read this post and reply with ONE JSON object: {{"organisation": "", "role": "", "location": "", "deadline": "YYYY-MM-DD or empty"}}.
Use only what the post says. Do not guess. Today is {today}.

Post:
{text}"""

ANALYST_TASK = """Using only the scout's facts and the post, decide for a third-year B.Tech AI & Robotics student in India who wants an on-site
summer 2027 internship in Bengaluru or Hyderabad (ISRO, DRDO, research fellowships, robotics, ML and software roles are all good; international
and remote-in-India are acceptable; never anything that asks her for money).
APPLY = clearly fits and is open; WATCH = fits but not open yet; MAYBE = unclear fit or missing details; SKIP = poor fit, wrong year or
eligibility, or looks untrustworthy. A deadline after {today} means it is still open.
Reply with ONE JSON object: {{"decision": "APPLY|MAYBE|WATCH|SKIP", "reason": "one short sentence"}}."""

DRAFTER_TASK = """If and only if the decision is APPLY, write a three-sentence note she could adapt when applying: who she is (third-year B.Tech
AI & Robotics student at VIT Chennai), why this role fits, and one thing she has built (PingFarm, a multilingual farmer advice assistant).
Use no other facts about her and invent nothing about the organisation. For any other decision reply with exactly: NONE"""


def build_runner(model_name: Optional[str] = None) -> Runner:
    """The real CrewAI crew, using Gemini. Needs `pip install crewai` and GEMINI_API_KEY in the environment."""
    for var, value in (("CREWAI_DISABLE_TELEMETRY", "true"), ("CREWAI_DISABLE_TRACKING", "true"),
                       ("CREWAI_TRACING_ENABLED", "false"), ("OTEL_SDK_DISABLED", "true")):
        os.environ.setdefault(var, value)   # never upload prompts or traces: they contain her opportunities and CV facts
    from crewai import LLM, Agent, Crew, Process, Task

    name =(model_name or os.environ.get("CA_GEMINI_MODEL", "gemini-2.5-flash")).split(",")[0].strip()
    llm = LLM(model=f"gemini/{name}", api_key=os.environ["GEMINI_API_KEY"], temperature=0.2)

    def agent(role: str, goal: str, backstory: str) -> Agent:
        return Agent(role=role, goal=goal, backstory=backstory, llm=llm, allow_delegation=False, verbose=False)

    scout = agent("Scout", "Extract the facts of an opportunity post exactly as written", "Careful, literal, never guesses a missing detail.")
    analyst = agent("Triage analyst", "Decide whether the student should apply", "Honest about fit and about untrustworthy offers.")
    drafter = agent("Drafter", "Draft a short application note without inventing facts", "Plain, specific, short.")

    def run(text: str, today: str) -> dict:
        t1 = Task(description=SCOUT_TASK.format(text=text[:3000], today=today or "unknown"), expected_output="one JSON object", agent=scout)
        t2 = Task(description=ANALYST_TASK.format(today=today or "unknown"), expected_output="one JSON object", agent=analyst, context=[t1])
        t3 = Task(description=DRAFTER_TASK, expected_output="three sentences or NONE", agent=drafter, context=[t1, t2])
        Crew(agents=[scout, analyst, drafter], tasks=[t1, t2, t3], process=Process.sequential, verbose=False).kickoff()
        return {"scout": t1.output.raw, "analyst": t2.output.raw, "draft": t3.output.raw}

    return run


def crew_triage(runner: Runner, text: str, today: str = "") -> Tuple[Verdict, str]:
    """Same contract as triage.triage, plus the drafter's note (empty unless the decision is APPLY)."""
    text = (text or "").strip()
    link = URL.search(text).group(0) if URL.search(text) else ""
    reason = rule_check(text)
    if reason:
        return Verdict("SKIP", f"Skipped by rule: {reason}.", link=link, by_rule=True), ""
    try:
        out = runner(text, today)
    except Exception as exc:  # a crew can fail in many ways; none of them may become a made-up verdict
        return Verdict("MAYBE", f"I could not read it with the crew ({type(exc).__name__}) so I did not judge it; check it yourself.", link=link), ""
    facts = extract_json(out.get("scout", "")) or {}
    judged = extract_json(out.get("analyst", ""))
    if not judged or str(judged.get("decision", "")).upper() not in VALID:
        return Verdict("MAYBE", "I could not tell what this is; check it yourself.", link=link), ""
    deadline = str(facts.get("deadline", "")).strip()
    if deadline and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", deadline):
        deadline = ""
    decision = str(judged["decision"]).upper()
    verdict = Verdict(decision, str(judged.get("reason", "")).strip()[:200] or "No reason given.",
                      str(facts.get("organisation", "")).strip()[:80], str(facts.get("role", "")).strip()[:100],
                      str(facts.get("location", "")).strip()[:60], deadline, link)
    note = str(out.get("draft", "")).strip()
    return verdict, ("" if decision != "APPLY" or note.upper().startswith("NONE") else note[:600])


def triage_for_command(model: Model, text: str, today: str, runner: Optional[Runner] = None) -> Verdict:
    """What the 'triage' command calls: the crew when CA_USE_CREW=1, otherwise the normal triage, unchanged.
    A broken crew set-up falls back to the normal triage instead of failing the command."""
    if crew_enabled():
        try:
            verdict, _note = crew_triage(runner or build_runner(), text, today)
            return verdict
        except Exception:
            pass
    return plain.triage(model, text, today)
