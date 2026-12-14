# VFJ backend (FastAPI)

All of `/api/*`: identity and tiers, resume RAG match, job search plus ranking agent, interview (voice tokens and text), help chat, billing stub/Stripe, privacy, cron. The design lives in `../docs/PRD-backend.md`.

## Run locally
```bash
cd backend
uv sync                                   # Python 3.12 venv + deps
uv run uvicorn main:app --reload --port 8000
open http://localhost:8000/api/docs       # interactive API docs (disabled in production)
uv run pytest -q                          # 74 tests, offline (AI + job APIs stubbed)
uv run ruff check app
```
Settings come from `../.env.local` (repo root) locally and from Vercel env vars in deploys. With no `DATABASE_URL`, local dev uses `backend/vfj.db` (SQLite).

## Layout
| Path | What |
|---|---|
| `app/config.py` | typed settings; refuses non-test Stripe keys and a missing AUTH_SECRET in prod |
| `app/ai/keypool.py` | Gemini key rotation (round_robin/failover), 429 cooldown, bad-key disable |
| `app/ai/gemini.py` | JSON / text / stream / embed / tool-loop / Live token; model fallback chain + circuit breaker |
| `app/security/` | sessions + guest merge (`identity`), tier→features (`entitlements`), `ratelimit` |
| `app/resume/` | parse (PDF/DOCX/TXT by magic bytes), sections → chunks, ingest + embeddings |
| `app/rag/store.py` | packed float32 vectors, cosine top-k over the viewer's own rows |
| `app/match/` | `keyword` (deterministic) and `ai` (RAG: requirements → evidence → judge → score → rewrites) |
| `app/jobs/` | `providers` (Remotive, The Muse, Greenhouse, Adzuna), `service` (fan-out, dedupe, cache), `agent` (tool-calling ranker) |
| `app/interview/` | persona (mirrors the prototype wording), plan, text turns, voice turns, scoring |
| `app/help/kb.py` | help-chat RAG over `content/kb/*.md` (auto re-index on change) |
| `app/billing.py` | stub ⇄ Stripe behind one `apply_subscription()` path |
| `app/routers/` | HTTP layer only |
| `app/sse.py` | progress-event stream that drives the UI's blur + LatticeLoader overlay |

## Streaming endpoints (SSE)
`POST /api/resume/match`, `/api/jobs/rank`, `/api/jobs/discover` and `/api/help/chat` emit `data: {json}` lines:
`progress {step,label,pct}` → optional `notice {message}` (degraded to a fallback) → `result {...}` | `error {status,message}`.
Help chat emits `sources`, then `delta {text}` …, then `done`.

## Voice interview flow (browser)
1. `POST /api/interview/sessions {mode:"voice", persona, job_id}` → plan + persona.
2. `POST /api/interview/sessions/:id/token` → `{token, model}`. It's single-use: start within 60 s, valid 30 min, locked to this session's prompt.
3. Browser connects to the Live API WebSocket (`v1alpha`) with the token as the API key; streams mic PCM 16 kHz; plays audio.
4. Transcription events → `POST /api/interview/sessions/:id/turns {turns:[{seq,who,text,t_ms}]}` (idempotent).
5. `POST /api/interview/sessions/:id/complete` → scores, wrap-up, debrief.
On 503 from step 2 (voice busy) or a denied mic → same session flow with `mode:"text"` and `/reply`.

## Deploy notes (read before the first Vercel deploy)
- Required Vercel env vars: `DATABASE_URL` (Neon; the app refuses to start without it outside local dev), `APP_ORIGIN` (`https://<domain>`), `GEMINI_API_KEYS`, `DEMO_PRO_PASSWORD`, `CRON_SECRET`. Optional: `EXTRA_ORIGINS`, Upstash, Adzuna, Resend, Google OAuth, Stripe (test).
- **Not yet verified on Vercel:** SSE streaming on the Python runtime. If Vercel buffers it, the final `result` still arrives, but the loader won't step through progress. Check this on the first deploy before debugging the frontend.
- **Not yet verified end-to-end:** opening a Live WebSocket session in a browser with the locked token config. Token minting is tested and works; connect-time config errors would show up during frontend voice work, in `mint_live_token` (`app/ai/gemini.py`).
