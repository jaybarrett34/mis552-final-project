"""ORM tables. Every user-owned row carries user_id with ON DELETE CASCADE, so deleting the
user row removes everything they own (the "delete my data" guarantee)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, utcnow


def _id() -> str:
    return uuid.uuid4().hex


def _owner() -> Mapped[str]:
    return mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), index=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    kind: Mapped[str] = mapped_column(String(8), default="guest")  # guest|user
    email: Mapped[str | None] = mapped_column(String(320), unique=True)
    username: Mapped[str | None] = mapped_column(String(40), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(200))
    name: Mapped[str | None] = mapped_column(String(120))
    tier: Mapped[str] = mapped_column(String(8), default="free")  # free|pro (guest tier derives from kind)
    tier_source: Mapped[str] = mapped_column(String(8), default="none")  # none|stub|stripe|admin
    role: Mapped[str] = mapped_column(String(8), default="user")  # user|staff
    origin: Mapped[str] = mapped_column(String(8), default="live")  # live|demo (created during a demo run)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)  # guests only


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie token
    user_id: Mapped[str] = _owner()
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class LoginToken(Base):
    """One-time magic-link / OAuth-state tokens."""

    __tablename__ = "login_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(16))  # magic|oauth_state
    email: Mapped[str | None] = mapped_column(String(320))
    guest_id: Mapped[str | None] = mapped_column(String(32))  # guest to merge on success
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class Subscription(Base):
    __tablename__ = "subscriptions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # stripe sub id or stub id
    user_id: Mapped[str] = _owner()
    provider: Mapped[str] = mapped_column(String(8))  # stub|stripe
    status: Mapped[str] = mapped_column(String(24))  # active|trialing|past_due|canceled|expired
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)  # monthly renewals anchor here
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class BillingEvent(Base):
    """Append-only billing history shown on the Plan & billing page."""

    __tablename__ = "billing_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _owner()
    kind: Mapped[str] = mapped_column(String(20))  # started|renewed|cancel_scheduled|cancel_undone|ended|payment_failed|expired
    provider: Mapped[str] = mapped_column(String(8))
    amount_cents: Mapped[int | None] = mapped_column(Integer)
    url: Mapped[str | None] = mapped_column(String(500))  # Stripe hosted invoice page
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class StripeEvent(Base):
    __tablename__ = "stripe_events"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    type: Mapped[str] = mapped_column(String(80))
    received_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Profile(Base):
    __tablename__ = "profiles"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    label: Mapped[str] = mapped_column(String(80))
    role_family: Mapped[str] = mapped_column(String(120), default="")
    locations: Mapped[list[str]] = mapped_column(JSON, default=list)
    job_type: Mapped[str] = mapped_column(String(24), default="Any")
    remote_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    grad_date: Mapped[str] = mapped_column(String(24), default="")
    keywords: Mapped[list[str]] = mapped_column(JSON, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Resume(Base):
    __tablename__ = "resumes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    source: Mapped[str] = mapped_column(String(8))  # upload|paste
    filename: Mapped[str | None] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    sections: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    embedded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ResumeChunk(Base):
    __tablename__ = "resume_chunks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    resume_id: Mapped[str] = mapped_column(String(32), ForeignKey("resumes.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = _owner()
    kind: Mapped[str] = mapped_column(String(8))  # bullet|section
    section: Mapped[str] = mapped_column(String(40))
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)  # packed float32
    norm: Mapped[float | None] = mapped_column(Float)


class Job(Base):
    """Shared job cache (not user-owned)."""

    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # f"{source}:{external_id}"
    source: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200))
    loc: Mapped[str] = mapped_column(String(200), default="")
    type: Mapped[str] = mapped_column(String(24), default="")
    mode: Mapped[str] = mapped_column(String(16), default="")
    remote: Mapped[bool] = mapped_column(Boolean, default=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime)
    url: Mapped[str] = mapped_column(String(1000), default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class SavedJob(Base):
    __tablename__ = "saved_jobs"
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(64), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class JobRanking(Base):
    __tablename__ = "job_rankings"
    __table_args__ = (UniqueConstraint("user_id", "resume_sha", "job_id"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    resume_sha: Mapped[str] = mapped_column(String(64))
    job_id: Mapped[str] = mapped_column(String(64))
    fit: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text)
    matched: Mapped[list[str]] = mapped_column(JSON, default=list)
    gaps: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SearchHistory(Base):
    """Last searches per user + target profile, so the Jobs screen restores on reload."""

    __tablename__ = "search_history"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    profile_id: Mapped[str | None] = mapped_column(String(32), index=True)
    q: Mapped[str] = mapped_column(String(80))
    job_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    sources: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class MatchReport(Base):
    __tablename__ = "match_reports"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    profile_id: Mapped[str | None] = mapped_column(String(32), index=True)
    resume_id: Mapped[str] = mapped_column(String(32), ForeignKey("resumes.id", ondelete="CASCADE"))
    job_id: Mapped[str | None] = mapped_column(String(64))
    jd_text: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(12))  # keyword|ai-fitness
    match_pct: Mapped[int] = mapped_column(Integer)
    report: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class InterviewSession(Base):
    __tablename__ = "interview_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    profile_id: Mapped[str | None] = mapped_column(String(32), index=True)
    job_id: Mapped[str | None] = mapped_column(String(64))
    resume_id: Mapped[str | None] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(8))  # voice|text
    persona: Mapped[dict[str, Any]] = mapped_column(JSON)
    plan: Mapped[list[str]] = mapped_column(JSON, default=list)  # planned questions
    system_prompt: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="created")  # created|live|scoring|scored|abandoned
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)


class InterviewTurn(Base):
    __tablename__ = "interview_turns"
    session_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("interview_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    who: Mapped[str] = mapped_column(String(4))  # ai|user
    text: Mapped[str] = mapped_column(Text)
    t_ms: Mapped[int] = mapped_column(Integer, default=0)


class InterviewScore(Base):
    __tablename__ = "interview_scores"
    session_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("interview_sessions.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = _owner()
    overall: Mapped[int] = mapped_column(Integer)
    fillers: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[int] = mapped_column(Integer)
    questions: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)  # criteria, answers, practice, filler breakdown


class KbChunk(Base):
    """Help-chat knowledge base (shared, rebuilt when content hash changes)."""

    __tablename__ = "kb_chunks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    doc: Mapped[str] = mapped_column(String(80))
    heading: Mapped[str] = mapped_column(String(200))
    text: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)
    norm: Mapped[float | None] = mapped_column(Float)


class LlmCall(Base):
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(32), index=True)  # not FK: survives user deletion, anonymized
    route: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(60))
    provider: Mapped[str] = mapped_column(String(16), default="gemini")  # claude|gemini|replay (+rec)
    mode: Mapped[str] = mapped_column(String(8), default="live", index=True)  # live|demo
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AgentTrace(Base):
    """One agent run (scout or ranker): every tool call the model made, for the grader view."""

    __tablename__ = "agent_traces"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str | None] = mapped_column(String(32), index=True)  # not FK: kept for grading, anonymized
    route: Mapped[str] = mapped_column(String(40))  # jobs.scout | jobs.rank
    provider: Mapped[str] = mapped_column(String(16))
    mode: Mapped[str] = mapped_column(String(8), default="live", index=True)
    max_steps: Mapped[int] = mapped_column(Integer, default=0)
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    final: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Ticket(Base):
    """Help-chat escalation to career center staff. Rules decide IF a conversation escalates; the triage
    model only ranks it. Resolution is always a human action in the admin panel."""

    __tablename__ = "tickets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_id)
    user_id: Mapped[str] = _owner()
    category: Mapped[str] = mapped_column(String(24), index=True)  # crisis|harassment|offer|legal|human|account|stuck|injection
    rules: Mapped[list[str]] = mapped_column(JSON, default=list)  # rule names that fired
    urgency: Mapped[int] = mapped_column(Integer, default=2)  # 1-5
    coaching_need: Mapped[int] = mapped_column(Integer, default=2)  # 1-5
    priority: Mapped[float] = mapped_column(Float, default=2.0, index=True)  # queue order
    summary: Mapped[str] = mapped_column(Text, default="")
    triage_by: Mapped[str] = mapped_column(String(8), default="rules")  # ai|rules
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="open", index=True)  # open|in_review|resolved
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str | None] = mapped_column(String(40))
    origin: Mapped[str] = mapped_column(String(8), default="live")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


@event.listens_for(User, "before_insert")
@event.listens_for(Ticket, "before_insert")
def _tag_origin(_mapper, _conn, target) -> None:
    """Rows created while the app runs in demo mode are tagged, so reports can separate demo from live."""
    from app.config import get_settings

    if get_settings().run_mode == "demo":
        target.origin = "demo"
