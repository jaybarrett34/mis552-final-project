"""Mock interview: presets, sessions, Live token, transcript turns, text replies, scoring."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import gemini
from app.db import get_db
from app.governance import safeguards
from app.interview import service as iv
from app.interview.persona import PRESETS, RUBRIC, Persona
from app.models import InterviewScore, InterviewSession, Job
from app.resume import service as resumes
from app.security import ratelimit
from app.security.identity import Viewer, get_viewer, require_feature

router = APIRouter(prefix="/api/interview", tags=["interview"])
PRO = require_feature("interview.text")


@router.get("/presets")
def presets(v: Viewer = Depends(get_viewer)):
    return {"presets": {k: {**p, "persona": Persona(**p["v"]).describe()} for k, p in PRESETS.items()},
            "rubric": [{"name": n, "hint": h} for n, h in RUBRIC], "locked": not v.can("interview.text")}


@router.post("/persona")
def persona_preview(p: Persona):
    """Pure function the UI can call (or mirror) to name the persona from slider values."""
    return p.describe()


class SessionIn(BaseModel):
    persona: Persona = Field(default_factory=Persona)
    mode: Literal["voice", "text"] = "voice"
    job_id: str | None = None
    questions: int = Field(5, ge=3, le=6)


@router.post("/sessions")
def create_session(body: SessionIn, db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    if body.mode == "voice" and not v.can("interview.voice"):
        raise HTTPException(402, "Voice interviews are a Pro feature.")
    job = db.get(Job, body.job_id) if body.job_id else None
    s = iv.create(db, v.user_id, body.persona, body.mode, job, resumes.latest(db, v.user_id), body.questions)
    return {"id": s.id, "mode": s.mode, "persona": s.persona, "plan": s.plan,
            "job": {"id": job.id, "title": job.title, "company": job.company} if job else None}


@router.get("/sessions")
def list_sessions(db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    rows = db.scalars(select(InterviewSession).where(InterviewSession.user_id == v.user_id)
                      .order_by(InterviewSession.started_at.desc()).limit(20))
    return [{"id": s.id, "mode": s.mode, "status": s.status, "persona": s.persona.get("name"), "startedAt": s.started_at}
            for s in rows]


@router.post("/sessions/{sid}/token")
def live_token(sid: str, request: Request, db: Session = Depends(get_db), v: Viewer = Depends(require_feature("interview.voice"))):
    """Ephemeral, single-use Live API token locked to this session's model + system prompt."""
    ratelimit.hit(request, "interview.token", v.tier, v.user_id)
    s = iv.get_owned(db, v.user_id, sid)
    if s.status in ("scoring", "scored"):
        raise HTTPException(409, "This interview is already finished.")
    from app.interview.service import _over_time

    if _over_time(s):
        raise HTTPException(409, "Time's up: interviews are capped at 10 minutes.")
    try:
        tok = gemini.mint_live_token(system_prompt=safeguards.redact(s.system_prompt).text)  # PII never leaves for voice either
    except gemini.AIUnavailable as e:
        raise HTTPException(503, "Voice is busy right now — switch to a text interview.") from e
    s.status = "live"
    return tok


class Turn(BaseModel):
    seq: int = Field(ge=1, le=10_000)
    who: Literal["ai", "user"]
    text: str = Field(min_length=1, max_length=4000)
    t_ms: int = Field(0, ge=0)


class TurnsIn(BaseModel):
    turns: list[Turn] = Field(max_length=50)


@router.post("/sessions/{sid}/turns")
def post_turns(sid: str, body: TurnsIn, request: Request, db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    """Voice mode: the browser saves transcript turns as they happen (idempotent by seq)."""
    ratelimit.hit(request, "interview.turn", v.tier, v.user_id)
    s = iv.get_owned(db, v.user_id, sid)
    return {"saved": iv.add_turns(db, s, [t.model_dump() for t in body.turns])}


class ReplyIn(BaseModel):
    answer: str | None = Field(None, max_length=4000)


@router.post("/sessions/{sid}/reply")
def reply(sid: str, body: ReplyIn, request: Request, db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    """Text mode: send an answer (or nothing, to start) → next interviewer message."""
    ratelimit.hit(request, "interview.turn", v.tier, v.user_id)
    s = iv.get_owned(db, v.user_id, sid)
    return iv.text_reply(db, s, (body.answer or "").strip() or None, v.user_id)


@router.post("/sessions/{sid}/complete")
def complete(sid: str, request: Request, db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    ratelimit.hit(request, "interview.score", v.tier, v.user_id)
    s = iv.get_owned(db, v.user_id, sid)
    sc = iv.complete(db, s, v.user_id)
    return iv.summary(s, sc)


@router.get("/sessions/{sid}/summary")
def summary(sid: str, db: Session = Depends(get_db), v: Viewer = Depends(PRO)):
    s = iv.get_owned(db, v.user_id, sid)
    return iv.summary(s, db.get(InterviewScore, sid)) | {
        "turns": [{"seq": t.seq, "who": t.who, "text": t.text} for t in iv.turns(db, sid)]}
