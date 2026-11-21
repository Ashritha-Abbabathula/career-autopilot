"""Compare the CrewAI triage with the normal single-prompt triage on opportunities you are already tracking.

For each tracked opportunity a short post is built from its public facts (name, organiser, place, mode, deadline, link and eligibility
note). The tracker's own `reasoning` and `decision` columns are left OUT, so neither triage sees the answer. Then:

    plain  = triage.triage(...)          one prompt
    crew   = crew_triage.crew_triage(...)  scout -> analyst -> drafter
    saved  = the decision already written in the tracker (earlier scouting, not ground truth)

and the script reports how often they agree. Agreement is not accuracy: it only says whether the crew changes the decisions.

    python scripts/compare_crew_triage.py --csv <opportunities.csv> --env-file <.env with GEMINI_API_KEY> [--limit 5]
Needs `pip install crewai` (use the career-autopilot venv) and a Gemini key. Calls the model about four times per row.
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ca import crew_triage, triage  # noqa: E402
from ca.llm import ModelError  # noqa: E402

TODAY = "2026-11-21"


class SimpleGemini:
    """Just enough of the Model protocol for a one-off script: generate(prompt, purpose) -> text, key in a header, never printed."""

    def __init__(self, model: str):
        self.model, self.key = model, os.environ["GEMINI_API_KEY"]

    def generate(self, prompt: str, purpose: str = "general") -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                           "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}}).encode()
        req = urllib.request.Request(url, data=body, headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    data = json.loads(r.read())
                return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()
            except Exception as exc:  # overloaded, rate-limited, offline
                last = exc
                time.sleep(3 * (attempt + 1))
        raise ModelError(f"model unavailable ({type(last).__name__})")


def post_from_row(r: dict) -> str:
    return (f"{r['name']}. {r['type']} run by {r['organiser']}. Location: {r['location']} ({r['mode']}). "
            f"Deadline: {r['deadline']}. Eligibility: {r['eligible']}. Link: {r['link']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--env-file", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--sleep", type=float, default=2.0)
    args = ap.parse_args()
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file)
    model_name = os.environ.get("CA_GEMINI_MODEL") or os.environ.get("PINGFARM_GEMINI_MODEL", "gemini-2.5-flash")
    model_name = model_name.split(",")[0].strip()
    os.environ["CA_GEMINI_MODEL"] = model_name

    rows = list(csv.DictReader(open(args.csv, encoding="utf-8")))
    rows = [r for r in rows if r.get("name")]
    if args.limit:
        rows = rows[: args.limit]
    plain_model, runner = SimpleGemini(model_name), crew_triage.build_runner(model_name)
    out = []
    for i, r in enumerate(rows, 1):
        text = post_from_row(r)
        plain = triage.triage(plain_model, text, TODAY)
        crew, note = crew_triage.crew_triage(runner, text, TODAY)
        out.append({"id": r["id"], "name": r["name"], "saved": r["decision"].strip().upper(), "plain": plain.decision, "crew": crew.decision,
                    "crew_reason": crew.reason, "draft_for_apply": bool(note)})
        print(f"[{i:2d}/{len(rows)}] saved={out[-1]['saved']:5s} plain={plain.decision:5s} crew={crew.decision:5s} {r['name'][:50]}", flush=True)
        time.sleep(args.sleep)

    def agree(a, b):
        return round(sum(x[a] == x[b] for x in out) / len(out), 3) if out else None

    summary = {"n": len(out), "model": model_name, "plain_vs_crew_agreement": agree("plain", "crew"),
               "plain_vs_saved_agreement": agree("plain", "saved"), "crew_vs_saved_agreement": agree("crew", "saved"),
               "decisions": {k: dict(Counter(x[k] for x in out)) for k in ("saved", "plain", "crew")},
               "crew_could_not_judge_rate": round(sum("could not" in x["crew_reason"].lower() for x in out) / len(out), 3) if out else None,
               "note": "agreement is not accuracy; 'saved' is earlier scouting, not ground truth; small set"}
    (ROOT / "eval").mkdir(exist_ok=True)
    with (ROOT / "eval" / "crew_comparison.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    (ROOT / "eval" / "crew_comparison_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
