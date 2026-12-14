# Failure cases and mitigations

Each was observed while building, diagnosed, and fixed. Cases 1-4 are also shown in the staff console's Grader view (`web/admin.html`).

## 1. A full resume match scored 12%
- **Observed:** a resume that covered a data analyst posting scored 12%. The recorded judge output (first line of `backend/demo/recordings/match.judge.jsonl`) marks almost every requirement "missing" with "No evidence snippets were assigned."
- **Diagnosis:** `match/ai.py` kept a 0.25 cosine threshold tuned for Gemini embeddings. The local embedder used in keyless mode scores real matches 0.15-0.39, so retrieval dropped most evidence and the judge saw almost none.
- **Fix:** each embedder carries its own threshold (`Embedder.min_score` in `ai/base.py`; 0.1 in `ai/embed_local.py`). Same resume and posting: 82%.

## 2. The usage ledger silently lost calls
- **Observed:** a transcript had 4 interview turns and a score; the ledger had 1 row and no score row.
- **Diagnosis:** ledger rows were written inline while the request held the SQLite write lock; the error was swallowed.
- **Fix:** rows are queued and written by a background thread (`BackgroundWriter` in `ai/base.py`); admin views flush before reading.

## 3. The help bot contradicted its own escalation
- **Observed:** a student being escalated was told to "check your school's career services."
- **Diagnosis:** the answer was generated before the ticket, so the model did not know a person was coming.
- **Fix:** when a rule fires, the prompt says an advisor will follow up (`help/kb.py`).

## 4. Agent tool results bypassed PII redaction
- **Observed (code audit):** only the first prompt of an agent run was redacted; tool results containing CV text reached the model as-is.
- **Fix:** every tool result is redacted in the shared dispatcher (`run_tool` in `ai/base.py`) for all providers.

## 5. Cached mode answered a different question
- **Observed:** in replay, a question about an offer deadline got the recorded answer about a double charge (recorded before fix 3, so it also told the student no one could help), and AI search showed a software-engineer run recorded for a different search, and the text interviewer repeated the same recorded closing line on every turn.
- **Diagnosis:** replay falls back to the latest recording for a feature when no exact match exists.
- **Fix:** help chat, triage, the scout and interview turns are exact-only and take their non-AI fallback otherwise (`EXACT_ONLY` in `ai/replay.py`; test `test_record_then_replay_without_a_key`). The README gives the TA a path that replays exactly.

## Known limitations (accepted)
- Rankings and resume matches in cached mode were recorded for one synthetic student (maya); other Pro students see those results.
- A bias audit of fit scores across groups is proposed, not built.
- Simplify listings have no full description, so live rankings judge on title, category, degrees and location only.
- Voice needs a Gemini key; the cached path uses text mode.
