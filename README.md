# Career Autopilot

A personal assistant on Telegram that plans a student's day, tracks internship applications, watches the application inbox and prepares drafts. **It never sends or posts anything on its own.**

Python 3.12 · SQLite · standard library only for the bot · 327 tests

## What it does

| Area | What you get |
|---|---|
| Daily plan | Today, the week or any date; tick, skip, move, or "I only have 3 hours" |
| Google Sheet | The study plan lives in a Sheet; ticks and moves travel both ways |
| Applications | A tracker; paste a link and it is judged and filed; reminders before deadlines |
| Safety filter | Posts that ask for a fee or use scam wording are skipped by fixed rules |
| Inbox | Reads application mail read-only: rejection, interview, deadline or reply |
| Drafts | Mails saved into Gmail Drafts; LinkedIn posts as pre-filled links |
| Habits | LeetCode and GitHub reminders (it never submits or commits for you) |
| Comfort | Buttons, numbered lists, undo, history, daily backups, a `status` check |

## How it works

```mermaid
flowchart LR
    U[Telegram] <--> B[Bot: router, handlers, scheduler, outbox]
    B <--> D[(SQLite)]
    B <--> S[Google Sheets]
    B <--> M[Gmail: read inbox, save drafts]
    B --> G[Gemini: free text only]
    B --> P[LeetCode and GitHub public data]
    D --> K[Daily backups]
```

A message is first read by a small fixed grammar. Only if that fails is a model asked what was meant, and its answer must be one of a fixed list of actions with enough confidence; otherwise the bot asks. Handlers change the database inside a journal, and the reply leaves through an outbox.

## Design ideas

- **Rules first, model second.** The model can suggest a command. It cannot act.
- **One door out.** Every outgoing message goes through one queue with a pause switch, quiet hours and a daily limit (`ca/outbox.py`).
- **Record before changing.** The journal stores the rows a command changed, so undo works for every command (`ca/journal.py`).
- **Three-way sync.** The bot remembers what it last saw in the Sheet, so it knows whether a person or the bot changed a value (`ca/schedule.py`).
- **Fail closed.** A broken or empty answer from a service changes nothing; unknown senders are ignored.
- **Everything outside is passed in.** Clock, network, model and sender can be faked, so tests need no internet.

Decisions and their trade-offs are in [DECISIONS.md](DECISIONS.md).

## Run it

Try it in a terminal, with no keys:

```
python -m ca.chat
```

Run the tests:

```
python -m unittest discover -s tests
```

On Telegram:

1. In Telegram, message @BotFather, send `/newbot`, and put the token in `.env` as `TELEGRAM_BOT_TOKEN` (copy `.env.example` to `.env`).
2. Message @userinfobot and put your numeric id in `.env` as `TELEGRAM_OWNER_CHAT_ID`. Press Start in your new bot.
3. `python -m ca.check_env` shows what is missing (never the values).
4. `python -m ca.run`. It polls Telegram, so no public address is needed. On Windows, `scripts/install_autostart.ps1` also starts it at sign-in.

Optional, all described in `.env.example`:

- `GEMINI_API_KEY`: free text and judging pasted posts. Without it, fixed commands still work.
- `GMAIL_ADDRESS`, `GMAIL_APP_PASSWORD`: save drafts into Gmail and read the inbox.
- `SHEET_WEBHOOK_URL` (`docs/sheet_script.gs`): mirror the application tracker into a Google Sheet.
- `SCHEDULE_WEBHOOK_URL` (`docs/schedule_script.gs`): keep the study plan in a Google Sheet. Edits made in the Sheet win.

A server setup script for an always-on Ubuntu machine is in [deploy/](deploy/README.md).

## An experiment: one prompt or a crew of agents?

`ca/crew_triage.py` is an optional second way to judge a pasted opportunity, with three CrewAI agents (`CA_USE_CREW=1`). Both versions judged the same 24 tracked posts (`scripts/compare_crew_triage.py`, results in `eval/`):

| | Single prompt | Crew |
|---|---|---|
| Matches the decision saved earlier | 62.5% | 41.7% |
| Model calls per post | 1 | about 3 |

The two agreed with each other on 70.8% of posts. The crew was not better, so it is off by default. This is one run on a small set, and the saved decisions are earlier judgements, not ground truth.

## Also here

`radar/` counts which skills appear in public job postings (Greenhouse, Lever and Ashby job boards). First run: 368 India tech postings from 37 boards, mostly senior roles, so treat the counts as a direction only.

```
python -m radar.run --companies data/companies.txt --paste data/paste --out out
```

## Status and limits

- Built for one person.
- Runs on a laptop today. The server script has not yet been run on a real server.
- Chat, Sheet sync, Gmail drafts and inbox reading have been used with real accounts. Several scheduled jobs are tested with fakes only and not yet proven over weeks.
- Mail is classified by rules and will miss unusual wording.
- The free model tier has daily limits.
- There is no automated test run on GitHub yet.

## Not included, on purpose

No LinkedIn or Reddit scraping, no automatic applying or sending, no fake streaks, no bot-check bypassing.

## How this was built

Built with Claude, an AI coding assistant, as a learning project: I set the requirements and made the product decisions, and the code was written in small tested steps. `PROJECT_IDEA.md`, `BACKLOG.md` and `SPRINT_LOG.md` are the original planning files and describe earlier ideas.
