# Career Autopilot (work in progress)

A personal WhatsApp assistant for one person: daily plan and calendar, replanning by text, application tracker, tailored resume drafts, inbox summary and outreach drafts. **Everything that goes out in the owner's name waits for her approval.** The running bot uses the free Gemini API.

**Status (2026-11-13):** slice CA-1 done (project scaffold, skills radar, settings loader, database schema). Not yet built: chat simulator, planner, WhatsApp webhook, resumes, triage. See `BACKLOG.md`.

## What exists now
- `radar/`: counts which skills appear in public job postings (Greenhouse, Lever and Ashby job-board APIs) for India-based tech roles and compares them with the owner's resumes.
- `ca/config.py`: settings from environment variables or a `.env` file; secrets are never printed (`Config.redacted()`).
- `ca/db.py`: SQLite schema (tasks, events, applications, facts, approvals, messages, model calls, settings), a kill switch, an approval lifecycle and a daily model-call cap.

## Run the tests
```
python -m unittest discover -s tests
```
(Python 3.12, standard library only so far.)

## Run the skills radar
```
python -m radar.run --companies data/companies.txt --paste data/paste --out out
```
Add company boards to `data/companies.txt`. Text you collected yourself goes in `data/paste/*.txt` (kept local, git-ignored). Reports land in `out/`.

## Results so far (from the first run, 2026-11-13)
60 company boards tried, 37 answered, 368 India tech postings kept (276 senior, 85 mid, 6 intern, 1 entry-level). For the 92 non-senior postings the most-asked skills were Python (43%), AWS (36%), scalable systems (35%), LLMs (34%), testing (34%) and agents (30%). **These are keyword counts on a small, senior-heavy sample, not a measure of the whole market.**

## Not included, on purpose
No LinkedIn or Reddit scraping or automation, no automatic applying, no bot-detection evasion. See `DECISIONS.md`.

## Optional: a CrewAI crew for triage (`CA_USE_CREW=1`)

`ca/crew_triage.py` is a second way to answer the `triage` command: three CrewAI agents run one after another, a **scout** (pulls out
organisation, role, location, deadline), an **analyst** (APPLY, MAYBE, WATCH or SKIP) and a **drafter** (a short note, for APPLY only).
It is off by default; the normal single-prompt triage runs unless `CA_USE_CREW=1`. The fixed rules (fees, scam wording) still run first
and the crew is never called for those; the result is the same validated verdict; a failed or nonsense crew answer becomes MAYBE, never a
made-up verdict; the crew only returns text, so nothing is sent without the usual approval. CrewAI telemetry and trace upload are switched
off in code. CrewAI is imported only when the crew is built, so the rest of the project still needs just the standard library
(`pip install "crewai[google-genai]"` to use it).

`scripts/compare_crew_triage.py` ran both triages on the 24 opportunities tracked so far (a short post built from each row's public facts,
without its saved decision or reasoning; model `gemini-flash-lite-latest`; results in `eval/`):

| | Single prompt | Crew |
|---|---|---|
| Agrees with the other triage | 70.8% (17 of 24) | 70.8% |
| Agrees with the decision saved earlier in the tracker | 62.5% | 41.7% |
| Decisions: APPLY / WATCH / MAYBE / SKIP | 2 / 3 / 11 / 8 | 2 / 1 / 15 / 6 |
| Could not judge (answer unusable, so MAYBE) | not measured | 16.7% (4 of 24) |

**The crew is not better.** It says MAYBE more often, misses WATCH, and on one post (FAST-SF 2027) says APPLY where the saved decision was
SKIP. It also makes about three model calls per post instead of one, which matters on the free daily cap. So it stays behind the flag.
Agreement is not accuracy, and the saved decisions are earlier scouting, not ground truth; one run on 24 posts.

## Known limits and untested parts
- Job level (intern, entry, mid, senior) is guessed from the title only.
- Skill detection is keyword matching, so it can over- or under-count.
- Nothing has been run against real WhatsApp or Gemini yet; those need the owner's keys.
- The free Gemini tier has quotas and its data terms can change.

## How this was built
Built with Claude's help as a learning project. Plain-English study notes live in the owner's private notes repo.


## Running it (Telegram)
1. In Telegram, message @BotFather, send `/newbot`, and copy the token into `.env` as `TELEGRAM_BOT_TOKEN`.
2. Message @userinfobot, copy your numeric id into `.env` as `TELEGRAM_OWNER_CHAT_ID`. Press Start in your new bot.
3. `python -m ca.check_env` shows what is still missing (never the values).
4. `powershell -File scripts/start_bot.ps1` starts the bot. No public address, tunnel or webhook is needed: it polls Telegram. On Windows, `scripts/install_autostart.ps1` also starts it at sign-in and restarts it if it stops; only one copy can run at a time.
`add <link>` reads an internship or hackathon page, fills a tracker row and watches the page; reminders come 7, 3, 1 and 0 days before a deadline. Unfinished tasks stay on their day (nothing moves by itself); `remind` lists them.

Reading mail: with the same Gmail settings the bot reads the inbox every 15 minutes, read-only and by plain rules (no mail goes to a model). A rejection marks the application rejected, interviews and deadlines become tasks, and `undo` or `reopen <name>` reverses a wrong rejection. With `SHEET_WEBHOOK_URL` set (see `docs/sheet_script.gs`), the Google Sheet is updated and rejected rows are struck through. The nightly check-in shows LeetCode, GitHub and the Sheet link.

Study plan in a Google Sheet: with `SCHEDULE_WEBHOOK_URL` set (see `docs/schedule_script.gs`), the plan is read from the Sheet's `Tasks` tab and the bot writes ticks, moved dates and skips back to it. Edits made in the Sheet win. No calendar page is made then.

Mail drafts: with `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` set, the bot saves each draft into Gmail's Drafts folder and adds a "check and send" task; without them it sends a link that opens the mail pre-filled. LinkedIn has no drafts API, so posts come with a link that opens LinkedIn's composer pre-filled. Nothing is sent or posted by the bot. When an application needs an email (the row says so, or the official page asks for a CV by mail) the bot writes it without being asked. With `RESUME_PYTHON` set, it also builds a resume for that mail using the private `resume_final/build_resume.py` and attaches it.

5. Without a Gemini key it still answers every fixed command (`today`, `week`, `apps`, `done`, `push`, `undo`, `pause`...). With a key, free text is interpreted too.
6. Try it without Telegram first: `python -m ca.chat`.

What is tested (all with fakes, no network): commands, approvals and undo, the outbox rules, the tracker and CSV import, the plan and morning card, replanning with undo, the model client (fallback, cap), intent validation, scheduler windows, LeetCode and GitHub readers, Telegram sending and polling (owner only), and the runner.
What is not tested: real Telegram, LeetCode, GitHub and Gemini responses; the first live run is the real test.

## Using it day to day
- **Tap, don't type:** a button row (Today, Pending, Drafts, Sheet, Help) stays under the chat, lists have a tick button per item that updates the message in place, and drafts have "I sent it" and "Skip".
- **Numbered lists:** `done 2` or `sent 1` means that item on the list last shown. Long lists have "Show more". `help` shows everything on one screen.
- **Undo anything:** ticks, moves, applications, added links, mail-driven rejections and drafts. `history` lists the last changes; `start fresh` clears an old backlog and can be undone. A mail already sent cannot be unsent.
- **Backups:** one a day by itself into `<private folder>/backups/` (14 daily and 8 weekly kept). `backup`, `backups` and `restore 1`; restoring asks first and saves the current state. Keys in `.env` are not part of a backup.
- **Health:** `status` shows Gmail, Sheet, scout and backup. A fault is reported once, with what to do.
