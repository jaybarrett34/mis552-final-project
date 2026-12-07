"""Help chat, billing, Stripe webhook, cron cleanup, health."""

from __future__ import annotations

import hmac
from datetime import timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from app import billing
from app.ai import llm
from app.ai.gemini import model_health
from app.ai.keypool import get_pool
from app.config import get_settings
from app.db import get_db, session_scope, utcnow
from app.help import kb
from app.models import AuthSession, InterviewSession, Job, LoginToken, SavedJob, User
from app.security import ratelimit
from app.security.identity import Viewer, require_account, require_feature
from app.sse import stream

router = APIRouter(prefix="/api", tags=["misc"])


# ── help chat ────────────────────────────────────────────────────────────────


class Msg(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    me: bool = True


class ChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=20)


@router.post("/help/chat")
def help_chat(body: ChatIn, request: Request, v: Viewer = Depends(require_feature("help.chat"))):
    ratelimit.hit(request, "help.chat", v.tier, v.user_id)
    msgs, uid = [m.model_dump() for m in body.messages], v.user_id

    def events():
        with session_scope() as db:
            yield from kb.answer(db, msgs, uid)

    return stream(events())


@router.get("/help/tickets")
def my_tickets(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    """The student's own escalations and their status/resolution (closes the loop on the help panel)."""
    from app.models import Ticket

    rows = db.scalars(select(Ticket).where(Ticket.user_id == v.user_id).order_by(Ticket.created_at.desc()).limit(20))
    return [{"id": t.id[:8], "category": t.category, "status": t.status, "summary": t.summary,
             "resolution": t.resolution if t.status == "resolved" else "", "created_at": t.created_at} for t in rows]


# ── billing ──────────────────────────────────────────────────────────────────


@router.post("/billing/checkout")
def checkout(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    return billing.checkout(db, db.get(User, v.user_id))


@router.get("/billing")
def billing_overview(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    return billing.overview(db, db.get(User, v.user_id))


@router.post("/billing/cancel")
def cancel(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    """Cancel at the end of the paid period (stays Pro until then)."""
    return billing.cancel(db, db.get(User, v.user_id))


@router.post("/billing/resume")
def resume(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    return billing.resume(db, db.get(User, v.user_id))


@router.post("/billing/portal")
def portal(db: Session = Depends(get_db), v: Viewer = Depends(require_account)):
    return billing.portal(db, db.get(User, v.user_id))


@router.post("/webhooks/stripe")
async def stripe_webhook(request: Request, stripe_signature: str = Header(""), db: Session = Depends(get_db)):
    billing.handle_webhook(db, await request.body(), stripe_signature)  # raw body for signature check
    return {"ok": True}


# ── cron ─────────────────────────────────────────────────────────────────────


@router.get("/cron/cleanup")
def cleanup(authorization: str = Header(""), db: Session = Depends(get_db)):
    secret = get_settings().cron_secret
    if not secret or not hmac.compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401)
    now = utcnow()
    expired_users = db.execute(delete(User).where(User.expires_at.is_not(None), User.expires_at < now)).rowcount
    db.execute(delete(AuthSession).where(AuthSession.expires_at < now))
    db.execute(delete(LoginToken).where(LoginToken.expires_at < now))
    abandoned = db.execute(update(InterviewSession).where(
        InterviewSession.status.in_(("created", "live")), InterviewSession.started_at < now - timedelta(hours=2)
    ).values(status="abandoned")).rowcount
    renewals = billing.reconcile_all(db, now)  # monthly renewals / period-end cancellations
    keep = select(SavedJob.job_id)
    stale_jobs = db.execute(delete(Job).where(Job.fetched_at < now - timedelta(days=14), Job.id.not_in(keep))).rowcount
    try:
        from app.jobs import simplify

        synced = simplify.sync(db)
    except Exception:
        synced = 0
    return {"expired_users": expired_users, "abandoned_interviews": abandoned, "stale_jobs": stale_jobs, "simplify_synced": synced,
            "subscriptions_reconciled": renewals}


# ── health ───────────────────────────────────────────────────────────────────


def _team_status(s) -> dict:
    """Counts only (no usernames): lets the owner confirm TEAM_ACCOUNTS parsed after a deploy."""
    from app.config import parse_team_accounts

    ok, bad = parse_team_accounts(s.team_accounts)
    return {"valid": len(ok), "skipped": len(bad)}


@router.get("/health")
def health(db: Session = Depends(get_db)):
    s = get_settings()
    try:
        db.execute(text("select 1"))
        db_ok = True
    except Exception:
        db_ok = False
    url = s.db_url
    return {
        "ok": db_ok,
        "env": s.vercel_env,
        "db": {"ok": db_ok, "kind": "postgres" if url.startswith("postgresql") else "sqlite",
               "ephemeral": url.startswith("sqlite:////tmp")},
        "ai": llm.status(),
        "keys": {p: get_pool(p).status() for p in ("TEXT", "EMBED", "LIVE")},
        "models_cooling": model_health(),
        "team_accounts": _team_status(s),
        "ratelimit": "upstash" if s.upstash_redis_rest_url else "memory",
        "jobs_cached": db.scalar(select(func.count()).select_from(Job)) if db_ok else None,
    }
