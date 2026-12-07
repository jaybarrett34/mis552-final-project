# PRD: VFJ Backend (full stack behind the prototype)

## Overview
**What:** A production-shaped backend for every `TODO(backend)` seam in `prototype/VFJ.dc.html`. It covers identity and tiers, resume RAG, a job-search agent, the voice and text mock interview, debrief, help chat, billing, privacy, and ops. It is deployed on Vercel at a Cloudflare-registered domain.
**Why:** The course rubric grades RAG, agents, AI-assisted coding, practicality and completeness. The site must be live and accept uploaded or entered documents.
**Scope:** Large. It is built in phases (see "Build order") so that every phase can be deployed.

---

## Stripe last, with stubs: caveats
Billing goes behind a `BillingProvider` interface: `StubBilling` now, `StripeBilling` last. Pro access is never read from Stripe directly. Everything reads **entitlements** from our own DB, so swapping providers changes nothing else.

| Caveat | What it means | Mitigation |
|---|---|---|
| Webhooks are the source of truth | Checkout redirecting to "success" ≠ paid. Real Stripe sets the tier through `customer.subscription.*` webhooks, which can arrive late, more than once, or out of order. A stub that flips `tier='pro'` on click does not behave like that. | The stub writes through the **same** `applySubscriptionEvent()` path that the webhook handler will use, and goes through the same `subscriptions` table. |
| Signature verification needs the raw body | `stripe.webhooks.constructEvent` fails if the body was parsed as JSON first. | Route handler uses `await req.text()`, the Node runtime, and no body parsing. |
| Idempotency | Stripe retries for up to 3 days, so duplicate events will arrive. | `stripe_events(id PK)` table; skip events already seen. |
| One webhook secret per environment | Local, preview and prod each need their own endpoint and `whsec_`. | `stripe listen --forward-to localhost:3000/api/webhooks/stripe` locally; register an endpoint for prod only. Previews use `StubBilling`. |
| Test mode only, ever | Live mode needs a verified business identity and bank account. Real charges on a class project raise legal and ToS problems, and the Vercel **Hobby plan is non-commercial only**. | `STRIPE_SECRET_KEY` must start with `sk_test_`, otherwise startup fails. Show a visible "Test mode, use 4242 4242 4242 4242" note in Checkout copy. |
| Demo Pro account vs billing | The shared demo login must be Pro with no subscription. | `entitlements.source = 'demo' | 'stripe' | 'stub' | 'admin'`. Demo accounts never touch billing. |
| Cancel / downgrade | Users need a way to cancel, and losing Pro must re-lock features without deleting data. | Stripe Customer Portal (`/api/billing/portal`); downgrade keeps data and only re-gates it. |
| Grading value | Probably worth ~0 rubric points. It costs about half a day done properly. | Last in the build order. The stub stays the default if time runs out. |

---

## Requirements

### Functional
- [ ] **FR1 Identity:** an anonymous guest session (cookie) is created on first visit. Sign-up (Google OAuth + email magic link via Auth.js) **merges** the guest's data into the new account.
- [ ] **FR2 Tiers/entitlements:** a `guest | free | pro` tier resolves to a feature map. Every Pro/Free API route enforces it on the server; the UI only mirrors it.
- [ ] **FR3 Demo Pro:** a shared credential (`demo@…` + a password given in the deck) gives each login its **own sandbox** user (Pro, `source='demo'`, expires after 24h). Graders never see each other's data.
- [ ] **FR4 Profiles:** CRUD for target profiles (role family, locations, job type, grad date), one of them active.
- [ ] **FR5 Resume ingest:** PDF or DOCX upload (≤5 MB) **or** pasted text → parsed → split into sections → chunked → embedded → stored. Text only; the raw file is discarded after parsing.
- [ ] **FR6 Resume match (RAG):** `{resumeId, jdText | jobId, mode}` returns `{matchPct, breakdown[], terms[], segments[], skills[], bullets[]}` with streamed progress. `keyword` mode is deterministic with no LLM (Guest/Free). `ai-fitness` mode adds implied skills and per-bullet rewrites (Pro).
- [ ] **FR7 Job search:** keyword + type + remote + location → aggregated postings from public job APIs, normalized and deduped, in posting order.
- [ ] **FR8 Job rank agent (Pro):** a tool-calling agent ranks postings against the active profile and resume, returning `{id, rank, fit 1–5, reason, matched[], gaps[]}`.
- [ ] **FR9 Discover (Pro):** the agent builds search queries from the profile and resume, runs them, and ranks the results ("roles for you").
- [ ] **FR10 Saved roles:** save/unsave for Free and Pro. A guest who tries to save is told to sign up.
- [ ] **FR11 Interview setup:** persona presets plus slider values → persona name/line (shared with the UI) → session created with job and resume context.
- [ ] **FR12 Voice interview (Pro):** the server issues an ephemeral Gemini Live token locked to model + system prompt. The browser streams the mic and receives audio, transcripts and turn events. The orb follows the `listening | thinking | speaking` state. Reconnects use session resumption, and transcript turns are saved to the server as they happen.
- [ ] **FR13 Text interview:** the same session model over a streamed text Q&A. It is the fallback when the mic is denied, voice is rate-limited, or the browser is unsupported.
- [ ] **FR14 Mic states:** prompt, granted, denied (with re-enable instructions), and no-device. All of them can fall back to text.
- [ ] **FR15 Scoring and wrap-up:** on completion, fillers are counted with a deterministic regex. The rubric (Structure, Specificity, Relevance, Concision, …) is scored per answer by an LLM, with rewrites and practice items. Wrap-up shows 4 stats.
- [ ] **FR16 Debrief:** combines the latest interview, the latest match report, and job-search activity for the active profile. Module toggles match the prototype props.
- [ ] **FR17 Help chat (Free+):** streamed answers grounded through RAG over a KB built from the site's FAQ, pricing, privacy page and how-tos, with sources cited.
- [ ] **FR18 Settings:** theme (client-only), profile switcher, plan display and manage-billing, data export (JSON), **delete my data** (hard delete of the DB rows, vectors and any blobs, then sign-out).
- [ ] **FR19 Billing:** `StubBilling` (an instant-Pro button labelled "class demo") → later `StripeBilling` (Checkout, Portal, webhooks).
- [ ] **FR20 Email (Resend):** magic-link sign-in, plus an optional "your debrief is ready" email.
- [ ] **FR21 Cron:** daily cleanup of expired guests and demo sandboxes and stale job-cache rows.
- [ ] **FR22 Competition page:** static. Images go through `next/image` and are reviewed for anonymization before launch.

### Non-functional
- [ ] **NFR1 Security:** see §Security. No secrets reach the client, every query is scoped to the owner, and all inputs are schema-validated (zod).
- [ ] **NFR2 Abuse/cost:** per-IP and per-user rate limits (Upstash), input-size caps, `maxOutputTokens` on every LLM call, Google budget alerts.
- [ ] **NFR3 Latency:** search ≤2 s when cached and ≤5 s when not. Match shows its first progress event in ≤1 s and finishes in ≤25 s. Voice round-trip feels conversational (handled by the Live API).
- [ ] **NFR4 Resilience:** each provider (LLM, jobs, email, billing) sits behind an interface with a timeout, a retry for idempotent calls, and a degraded fallback (fixtures). The demo still works if a third-party API is down.
- [ ] **NFR5 Observability:** Sentry (errors), Vercel Analytics + Speed Insights, structured logs with a request ID, and an LLM usage log table (tokens and latency per call), which also feeds the deck.
- [ ] **NFR6 Privacy:** a privacy page states what is stored, that Gemini free-tier inputs may be used by Google, how long data is kept, and how deletion works.
- [ ] **NFR7 Testability:** Vitest unit tests for pure logic (keyword match, fillers, entitlements, scoring math) and Playwright E2E against `next dev` and the live URL.

---

## User stories
- As a **guest**, I paste my resume and a job description and get a keyword match, so I can see value before signing up.
- As a **free** student, I save roles, keep a target profile and ask the help chat questions, so my search is organized.
- As a **Pro** student, I see ranked jobs with reasons, AI resume fixes, and a live voice interview for a specific posting, so I can prepare for real interviews.
- As a **grader**, I log in with the demo credentials and use every Pro feature in my own sandbox.
- As **any user**, I can delete everything about me in one click.

---

## Technical approach

### Stack (revised 2026-11-03: backend is FastAPI)
- **One Vercel project, two services** (`vercel.json` `services`). `web/` is Next.js and serves only the UI. `backend/` is FastAPI on Python 3.12 and owns **all** of `/api/*`, including every Gemini call and Live-token minting, so there is one key pool, in Python.
- **Backend libraries:** FastAPI · pydantic v2 / pydantic-settings · SQLAlchemy 2 (sync) · `google-genai` · `pypdf` + `python-docx` · `httpx` · pytest + ruff. `uv` manages the environment.
- **DB:** Postgres (Neon) in prod and SQLite for local dev and tests, with the engine chosen from `DATABASE_URL`. **Deliberate deviation from pgvector:** embeddings are stored as packed float32 blobs, and cosine similarity is computed in Python over the *viewer's own* chunks. That is at most a few hundred per user, plus a small KB. The result is one code path and zero extensions; pgvector can be added later behind `rag/store.py`.
- **Identity:** opaque session tokens (only the SHA-256 is stored) in an httpOnly cookie, owned by FastAPI. Email magic link (Resend, or printed to the console in dev) plus Google OAuth when its env is set. This replaces Auth.js.
- **Rate limiting:** in-memory by default, Upstash REST when its env is present.
- Wherever the sections below say Drizzle, Auth.js, `proxy.ts` or `app/api/**/route.ts`, read the matching module in `backend/app/`.

### Gemini key split (3 keys, ideally 3 GCP projects → separate quotas)
| Env var | Used for |
|---|---|
| `GEMINI_KEY_TEXT` | generation: match, agent, scoring, help chat |
| `GEMINI_KEY_EMBED` | embeddings (ingest, KB, queries) |
| `GEMINI_KEY_LIVE` | issuing ephemeral Live tokens only |

Model IDs live in `lib/ai/models.ts`, can be overridden by env, and are checked in AI Studio before use. They are never hard-coded inside features. Keys are **not** round-robined to get around rate limits.

### Request flows

**A. Identity**
```
first visit ─▶ proxy.ts: no session cookie → create users(kind='guest') → set signed httpOnly cookie
sign-up ─────▶ Auth.js callback → mergeGuest(guestId → userId) in one transaction → delete guest
demo login ──▶ POST /api/auth/demo (shared password, rate-limited) → new sandbox user(kind='demo', tier pro, expires 24h)
every route ─▶ getViewer() → {userId, kind, entitlements}; requireFeature('ai_rank') throws 402/403
```

**B. Resume ingest → match (RAG)**
```
POST /api/resumes  (multipart file | {text})
  validate (type by magic bytes, ≤5MB) → parse (unpdf/mammoth) → normalize whitespace
  → section split (Experience/Education/Skills/Projects heuristics) → bullets extracted
  → chunk (per bullet + per section, ~300 tokens, overlap 1 line)
  → embed batch (GEMINI_KEY_EMBED) → INSERT resumes, resume_chunks(vector)
  ← {resumeId, sections, bulletCount}

POST /api/resume/match  {resumeId, jdText | jobId, mode}   → SSE stream
  1 progress "Reading job description"   LLM structured: requirements[{term, weight, required, category}]
  2 progress "Finding evidence"          per requirement: embed → pgvector top-k=4 from user's chunks
  3 progress "Judging fit"               LLM structured per requirement: have|implied|missing + evidence chunkId
                                          (keyword mode: exact/stem/synonym match only, no LLM)
  4 progress "Scoring"                   matchPct = Σ weight·score / Σ weight  (deterministic, have=1, implied=.5)
                                          segments = JD text spans with offsets → kind
  5 progress "Rewriting bullets" (Pro)   LLM per weak bullet: score 1–5, issue, rewrite (grounded in the bullet only)
  ← final event: full report; INSERT match_reports
```

**C. Job search + agent rank**
```
GET /api/jobs/search?q&type&remote&loc&page
  cache key hash(params) in Redis (TTL 1h) → miss: fan out to JobsProviders in parallel
  (Adzuna, Remotive, Greenhouse/Lever board JSON, USAJOBS) each with a 4s timeout
  → normalize {id, source, title, company, loc, type, mode, posted, url, snippet, descriptionHtml}
  → dedupe (company+title+loc) → upsert jobs → return in posting order

POST /api/jobs/rank {jobIds, profileId}   (Pro)
  agent (AI SDK tools, maxSteps ≈ 8):
    get_profile()                        → active profile + resume summary
    get_job(id)                          → stored description
    search_resume_evidence(query)        → pgvector top-k over the user's chunks
    submit_ranking([{id,fit,reason,matched,gaps}])  ← final tool, zod-validated
  cache per (resumeId hash, jobId) in job_rankings
POST /api/jobs/discover {profileId}  (Pro): agent also has search_jobs(q) and builds its own queries
```

**D. Interview (voice + text share one session model)**
```
POST /api/interview/sessions {persona sliders, jobId?, resumeId?, mode:'voice'|'text'}
  build system prompt server-side (persona + JD requirements + resume summary + question plan)
  INSERT interview_sessions(status='created')
POST /api/interview/sessions/:id/token   (Pro, voice)
  @google/genai authTokens.create: uses=1, newSessionExpire 1m, expire 30m,
  liveConnectConstraints {model, systemInstruction, responseModalities:[AUDIO],
  input/output transcription on}  → {token}
browser: connect Live WS with token → mic PCM 16k → server VAD
  events → orb state (speaking on model audio, thinking on turn end before audio, listening otherwise)
  transcripts → POST /api/interview/sessions/:id/turns (batched every few seconds; idempotent by turnSeq)
  goAway / ~10 min → reconnect with sessionResumption handle
text mode: POST /api/interview/sessions/:id/turns {answer} → streamed next question (same prompt)
POST /api/interview/sessions/:id/complete
  fillers = regex over user turns; per-answer LLM rubric scoring + rewrite; practice items
  → UPDATE status='scored', INSERT interview_scores   (runs in after() so the response returns quickly)
GET  /api/interview/sessions/:id/summary  → wrap-up stats + debrief data
```

**E. Help chat**
```
build step: scripts/build-kb.ts embeds /content/kb/*.md → kb_chunks
POST /api/help/chat {messages}  (Free+) → retrieve top-k kb_chunks → streamText with citations
```

**F. Billing**
```
StubBilling:   POST /api/billing/checkout → applySubscriptionEvent({status:'active', source:'stub'})
StripeBilling: POST /api/billing/checkout → Checkout Session (test) → redirect
               POST /api/webhooks/stripe  → verify raw body → dedupe event id → applySubscriptionEvent
               POST /api/billing/portal   → Customer Portal URL
```

**G. Privacy and ops**
```
GET    /api/me/export   → JSON of everything owned by the user
DELETE /api/me/data     → transaction: delete chunks, reports, sessions, saved, profiles, user; Stripe customer delete (if any)
GET    /api/cron/cleanup (Vercel Cron, CRON_SECRET bearer) → expired guests/demo, stale jobs
GET    /api/health      → db + redis + provider pings
```

### Data model (Drizzle, Postgres)
```
users(id, kind guest|user|demo, email?, name?, created_at, expires_at?)
accounts/sessions/verification_tokens        -- Auth.js adapter tables
entitlements(user_id PK, tier guest|free|pro, source stub|stripe|demo|admin, updated_at)
subscriptions(id, user_id, stripe_customer_id?, stripe_sub_id?, status, current_period_end)
stripe_events(id PK, type, received_at)
profiles(id, user_id, label, role_family, locations[], job_type, grad_date, is_active)
resumes(id, user_id, profile_id?, source upload|paste, filename?, text, sections jsonb, sha256, created_at)
resume_chunks(id, resume_id, user_id, kind section|bullet, section, text, embedding vector(768))
jobs(id, source, external_id, title, company, loc, type, mode, posted_at, url, snippet, description, fetched_at)
saved_jobs(user_id, job_id, created_at, PK(user_id, job_id))
job_rankings(user_id, resume_sha, job_id, fit, reason, matched[], gaps[], created_at)
match_reports(id, user_id, resume_id, job_id?, jd_text, mode, report jsonb, match_pct, created_at)
interview_sessions(id, user_id, job_id?, resume_id?, mode voice|text, persona jsonb, status, started_at, ended_at)
interview_turns(session_id, seq, who ai|user, text, t_ms, PK(session_id, seq))
interview_scores(session_id PK, overall, fillers, criteria jsonb, answers jsonb, practice jsonb)
kb_chunks(id, doc, heading, text, embedding vector(768))
llm_calls(id, user_id?, route, model, input_tokens, output_tokens, ms, ok, created_at)
```
Every table that holds user data has `user_id`, and every query goes through repo functions that take `viewer.userId`. Vector search always filters `WHERE user_id = $viewer`.

### Entitlements map
| Feature key | guest | free | pro |
|---|---|---|---|
| `jobs.search`, `resume.keyword`, `competition` | ✓ | ✓ | ✓ |
| `jobs.save`, `profiles`, `help.chat`, `settings`, `interview.setup.view` | | ✓ | ✓ |
| `jobs.rank`, `jobs.discover`, `resume.ai`, `interview.voice`, `interview.text`, `debrief.interview` | | | ✓ |

### Rate limits (Upstash sliding window, per user and per IP; values are initial)
| Route | guest | free | pro/demo |
|---|---|---|---|
| resume ingest | 5/h | 20/h | 40/h |
| resume match | 5/h | 20/h | 40/h |
| jobs search | 30/h | 60/h | 120/h |
| jobs rank/discover | — | — | 20/h |
| interview token | — | — | 6/h, 1 concurrent |
| help chat | — | 30/h | 60/h |
| demo login | 10/h per IP | | |

### Files to create
| File | Purpose |
|---|---|
| `proxy.ts` | guest cookie, security headers/CSP |
| `lib/env.ts` | zod-validated env, server-only; fails if a Stripe key isn't `sk_test_` |
| `lib/auth/*` | Auth.js config, `getViewer`, `mergeGuest`, demo sandbox |
| `lib/entitlements.ts` | tier → feature map, `requireFeature` |
| `lib/db/schema.ts`, `lib/db/repo/*.ts` | Drizzle schema, owner-scoped queries |
| `lib/ai/models.ts`, `lib/ai/clients.ts` | model IDs, per-key Google clients, usage logging |
| `lib/resume/{parse,sections,chunk,keyword}.ts` | ingest pipeline + deterministic matcher |
| `lib/rag/{embed,retrieve}.ts` | embedding batches, pgvector search |
| `lib/match/{requirements,judge,score,rewrite}.ts` | the match pipeline steps |
| `lib/jobs/providers/{adzuna,remotive,greenhouse,usajobs,fixtures}.ts`, `lib/jobs/aggregate.ts` | job sources |
| `lib/agent/{tools,rank,discover}.ts` | agent definitions |
| `lib/interview/{persona,prompt,score,fillers}.ts` | interview logic, shared with UI persona naming |
| `lib/billing/{provider,stub,stripe}.ts` | billing interface |
| `lib/ratelimit.ts`, `lib/log.ts` | Upstash limiter, request-ID logger |
| `app/api/**/route.ts` | the endpoints above |
| `content/kb/*.md`, `scripts/build-kb.ts`, `scripts/seed.ts` | help-chat KB, demo/fixture seed |
| `vercel.json` | cron schedule |
| `tests/unit/*`, `tests/e2e/*` | Vitest, Playwright |

### Dependencies / accounts needed
Vercel (Hobby) · Cloudflare Registrar domain · Neon + Upstash (Vercel Marketplace, free) · Google AI Studio ×3 keys · Adzuna app_id/key · Google OAuth client · Resend (domain verified via Cloudflare DNS) · Sentry · Stripe test account (last).

---

## Security (built in, then pentested)
- **Secrets:** `server-only` imports, no `NEXT_PUBLIC_` secrets, `.env*` gitignored, secret scanning on the repo.
- **Authz:** owner-scoped repo layer and no raw IDs trusted from the client, so one user can't read another's data by guessing IDs. Tier checks on the server.
- **Input:** zod on every body/query. Uploads checked by magic bytes and size, parsed in memory, PDF parsing time-limited.
- **LLM:** uploaded text is wrapped as data with a fixed system prompt. Output is structured and schema-validated. Agent tools are read-only and scoped to the viewer. No tool that fetches arbitrary URLs (prevents server-side request forgery). `maxOutputTokens` and step limits on every call.
- **Live tokens:** single-use, short expiry, locked to model and prompt, rate-limited, Pro-only.
- **Web:** CSP (self, plus Google Live `wss://generativelanguage.googleapis.com`, Sentry, Vercel), HSTS, `X-Content-Type-Options`, `frame-ancestors 'none'`. SameSite=Lax httpOnly cookies, plus Origin checks on mutations.
- **Webhooks/cron:** Stripe signature check; cron routes require `CRON_SECRET`.
- **Pentest pass:** OWASP Top 10 against the live URL (cross-user data access, tier bypass, token-route abuse, injection through resume text, upload fuzzing), `npm audit`, then a `security-auditor` agent review.

## Edge cases & error handling
| Scenario | Expected behavior |
|---|---|
| Scanned/image-only PDF (no text layer) | 422 "We couldn't read text from this PDF — paste it instead"; the paste box gets focus |
| JD pasted is 50 words or 20k words | min 30 words → 422; over 8k words → trimmed to 8k with a notice |
| Gemini 429 / quota | match: fall back to keyword mode with a banner. Rank: posting order + "AI rank unavailable". Voice: switch to text interview |
| A job provider is down | the other providers still return results; all down → fixtures with a "demo data" badge |
| Mic denied / no device / Safari quirks | denied-state UI with how to re-enable; "Continue in text" |
| Live socket drops mid-interview | auto-resume with the handle; turns already saved; if the resume fails, end the session and score what exists |
| User closes the tab mid-interview | session stays `in_progress`; cron marks it abandoned after 2h; partial scoring offered on return |
| Guest signs up after work | guest's resumes/reports/saved roles merged into the account |
| Demo password leaks | each login is a sandbox with a 24h expiry, rate-limited; password can be rotated by env var |
| Stripe webhook arrives before the redirect | the UI polls entitlements for a few seconds after checkout |
| Duplicate webhook / out of order | deduped by event ID; the subscription status with the latest `current_period_end` wins |
| Delete my data during active session | session ends, token revoked by expiry, all rows deleted in one transaction |

## Acceptance criteria
- [ ] AC1: On the live custom domain, a guest uploads a PDF and a JD and gets a keyword match report in ≤25 s.
- [ ] AC2: A demo Pro login gets an AI-mode match with implied skills, bullet rewrites, and evidence linking to resume chunks.
- [ ] AC3: Job search returns real postings from at least 2 providers. Pro shows an agent-produced rank, fit, reason and matched skills/gaps, and the tool-call trace is logged.
- [ ] AC4: A Pro user completes a ≥3-question voice interview. The orb states follow real events, the transcript is saved, and the debrief shows scores, fillers and rewrites.
- [ ] AC5: With the mic denied, the same interview finishes in text mode.
- [ ] AC6: Free user calling a Pro route directly (curl) gets 403; user A cannot read user B's report by ID (404).
- [ ] AC7: Delete my data leaves zero rows for that user in every table.
- [ ] AC8: The help chat answers "What does Pro add?" with a cited KB source.
- [ ] AC9: The stub upgrade makes a Free user Pro. With Stripe enabled, a test-card checkout does the same through the webhook path only.
- [ ] AC10: Playwright suite passes on the production URL (all nav paths, gates, 360px, both themes).

## Build order (each phase deployable)
1. Scaffold, env, DB, guest identity, entitlements, deploy to the domain
2. Resume ingest + keyword match (Guest value works end to end)
3. RAG AI match (Pro) + demo sandbox login
4. Job providers + search + agent rank/discover + saved roles
5. Text interview + scoring + wrap-up + debrief
6. Voice interview (Live tokens, mic states, resumption)
7. Help chat KB, settings, export/delete, cron, email
8. Security hardening + pentest + Playwright sweep
9. Stripe (test) behind `BillingProvider`, only if time is left

## Out of scope
Live payments · mobile apps · recruiter/employer side · scraping LinkedIn/Indeed · storing raw resume files long-term · multi-language.

## Open questions
- [ ] Are the 3 Gemini keys in 3 separate GCP projects?
- [ ] Domain name chosen? (needed for Auth.js callback URLs, Resend DNS, Stripe URLs)
- [ ] OK with Neon + Upstash via the Vercel Marketplace (free)?
- [ ] Which of the 26 competition screenshots survive the anonymization review?
