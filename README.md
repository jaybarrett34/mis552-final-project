# VFJ: AI career coach for college students

MIS 552 final project. A web app that helps students find roles, fix their resume against a specific posting,
and rehearse interviews with a voice AI interviewer. Domain idea: `ihatelinkedinandindeed.fyi`.

| Part | What it is |
|---|---|
| `web/` | The front end: the Claude Design prototype, wired to the API through `web/vfj-api.js` |
| `backend/` | FastAPI on Python 3.12: identity and tiers, RAG resume match, AI job search and rank agent, voice/text interviews, debrief, help chat, Stripe billing |
| `prototype/` | The original design handoff, kept untouched as the visual reference |
| `docs/` | `HANDOFF.md` (design brief) and `PRD-backend.md` (backend plan) |

## AI techniques (what the rubric asks for)
- **RAG:** every resume and experience entry ("Your CV") is chunked and embedded with Gemini. Resume match, job ranking and the help chat retrieve evidence by cosine similarity before generating.
- **Agents:** job ranking is a tool-calling loop (`get_profile`, `get_job`, `search_resume_evidence`, `submit_rankings`). AI search & rank plans its own queries first.
- **Voice:** the mock interview uses the Gemini Live API from the browser with a short-lived, server-minted, locked token.
- **AI-assisted coding:** built with Claude Code.

## Run locally
```bash
cp .env.example .env.local          # then add GEMINI_API_KEYS (see the comments in the file)
cd backend
uv sync
uv run uvicorn main:app --reload --port 8000
open http://localhost:8000          # dev serves web/ and /api from one origin
```
Seeded accounts: `demo` / `123` (Pro) and `free` / `123` (Free).

Tests: `cd backend && uv run pytest -q`. They run offline: AI and job sources are stubbed, Stripe webhooks are signed locally.

## AI providers, demo mode, staff console
- **One AI facade** (`backend/app/ai/llm.py`). Features never call a vendor directly. `LLM_PROVIDER` picks Claude CLI (`claude -p`, your signed-in Claude account), Gemini (key pool), or Replay (recorded runs, no key). Voice interviews always use Gemini Live.
- **Safeguards on every call** (`backend/app/governance/safeguards.py`): PII redaction before any provider sees text, a prompt-injection screen, and `<data>` delimiters with an instruction hierarchy.
- **Jobs**: sources only ingest into the `jobs` table, which is the single source of truth (`backend/app/jobs/sources.py`, `repository.py`). AI search uses two agents: a scout with a `search_jobs` tool, then a ranker with `search_resume_evidence`.
- **Help escalation** (`backend/app/help/escalation.py`): rules decide whether a chat escalates, a triage model ranks the case (it can't drop below the rule floor), and tickets go to a staff queue. A crisis message gets a fixed safety reply with no model involved.
- **Staff console** at `/admin.html` (role `staff`): escalation queue, ticket review and resolution (needs a written note), account usage, AI usage and cost by provider, daily reports. Every view filters live vs demo.

Demo mode (separate DB, synthetic data, every row and AI call tagged `demo`):
```bash
cd backend
uv run python scripts/demo.py                         # Claude login if installed (runs recorded), else cached replay
uv run python scripts/demo.py --provider replay       # cached only, no key (TA grading)
uv run python scripts/demo.py --reset            # fresh demo DB, live on Claude if installed, recorded
```
Students `maya`, `dev`, `lena`, `sam` and staff `staff`, all with password `123`, exist in the demo DB only. Regenerate synthetic data with `uv run python scripts/make_synthetic.py`.

## Billing
`BILLING_PROVIDER` controls checkout:
- `disabled` (current default): the full upgrade flow is shown, but checkout always answers "Payments are temporarily unavailable. You have not been charged."
- `auto`: real Stripe Checkout, Customer Portal and webhooks whenever `STRIPE_SECRET_KEY` and `STRIPE_PRICE_ID` are set (test keys only).

Renewals are monthly, anchored to the start day (Jan 31 → Feb 28 → Mar 31). Cancel keeps Pro until the paid period ends. See `backend/scripts/stripe_setup.py` to set up Stripe.

## Accounts
- **Sign-up** creates Free accounts. Usernames are 3–40 characters `[a-z0-9_.-]`, and some names are reserved. Passwords need 8+ characters, can't be common, and can't contain the username.
- **Settings:** change password (signs out other devices), sign out of all devices, export data, delete account.
- **Team accounts (server-side only).** No HTTP route exists for this. Each teammate's entry is made on a trusted machine:
  ```bash
  cd backend && uv run python -m app.cli team-entry alex pro   # hidden password prompt → prints alex:scrypt$...:pro
  ```
  Paste the entries, comma-separated, into `TEAM_ACCOUNTS` in the Vercel dashboard (Sensitive), then redeploy. The accounts are created or updated on startup, and the env var is the source of truth. Other console commands (`create-user`, `reset-password`, `set-tier`, `delete-user`, `list-users`) talk to `DATABASE_URL` directly and ask for confirmation when the target is Postgres.
- **Shared seeded accounts** (`demo`/`123` Pro, `free`/`123` Free) have a fixed plan and password. Turn them off with `SEED_ACCOUNTS=` (set to empty).

## Proving the voice interview
`backend/tests/e2e/voice_live.py` drives the real UI in Chromium with a fake microphone (a WAV made with macOS `say`). It checks the greeting, the transcribed answer, the follow-up, the automatic end when the interviewer closes, scoring, and the wrap-up.

## Deploy (Vercel)
`vercel.json` defines two services: `backend` (FastAPI, `/api/*`) and `web` (static). There's also a daily cron for cleanup, Simplify sync and subscription renewals.

Required env vars:
- `DATABASE_URL` (Neon Postgres)
- `APP_ORIGIN` (https://your-domain)
- `GEMINI_API_KEYS`
- `CRON_SECRET`

Recommended: Upstash Redis (`UPSTASH_REDIS_REST_URL`/`TOKEN`) for shared rate limits, and the Stripe vars above. See `backend/README.md` for details and caveats.

## Data and privacy
Resumes are stored as extracted text, never as files. Users can export or delete all of their data from Settings. The **Privacy & legal** page in the app has the full policy, the terms, the AI and data-processing notes, and the cookie notice.
