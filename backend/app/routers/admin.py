"""Staff console API (role = staff). Account usage, AI usage and cost by provider, the escalation queue, and
ticket resolution. Every view can be filtered to live or demo traffic (`mode`), since demo runs are tagged."""

from __future__ import annotations

from datetime import timedelta
from statistics import median
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.orm import Session

from app.ai import llm
from app.ai.base import flush_all
from app.db import get_db, utcnow
from app.models import AgentTrace, InterviewSession, JobRanking, LlmCall, MatchReport, Ticket, User
from app.security.identity import Viewer, require_staff

router = APIRouter(prefix="/api/admin", tags=["admin"])
Mode = Literal["all", "live", "demo"]


def _since(days: int):
    return utcnow() - timedelta(days=days)


def _mode(stmt, col, mode: Mode):
    return stmt if mode == "all" else stmt.where(col == mode)


def _ticket(t: Ticket, username: str | None, full: bool = False) -> dict:
    d = {"id": t.id, "short": t.id[:8], "user": username, "category": t.category, "rules": t.rules,
         "urgency": t.urgency, "coaching_need": t.coaching_need, "priority": t.priority, "summary": t.summary,
         "triage_by": t.triage_by, "status": t.status, "resolution": t.resolution, "resolved_by": t.resolved_by,
         "origin": t.origin, "created_at": t.created_at, "resolved_at": t.resolved_at}
    if full:
        d["transcript"] = t.transcript
    return d


@router.get("/overview")
def overview(days: int = Query(7, ge=1, le=90), mode: Mode = "all", db: Session = Depends(get_db),
             v: Viewer = Depends(require_staff)):
    flush_all()  # include rows still queued by the background writers
    since = _since(days)
    calls = _mode(select(LlmCall.provider, LlmCall.route, func.count(), func.sum(LlmCall.input_tokens),
                         func.sum(LlmCall.output_tokens), func.avg(LlmCall.ms),
                         func.sum(case((LlmCall.ok.is_(False), 1), else_=0)), func.sum(LlmCall.cost_usd))
                  .where(LlmCall.created_at >= since), LlmCall.mode, mode).group_by(LlmCall.provider, LlmCall.route)
    by_route = [{"provider": p, "route": r, "calls": n, "in_tokens": int(i or 0), "out_tokens": int(o or 0),
                 "avg_ms": int(ms or 0), "errors": int(e or 0), "cost_usd": round(float(c or 0), 4)}
                for p, r, n, i, o, ms, e, c in db.execute(calls)]
    users = _mode(select(User.tier, User.role, func.count()).where(User.kind == "user"), User.origin, mode).group_by(User.tier, User.role)
    tickets = _mode(select(Ticket.status, func.count()), Ticket.origin, mode).group_by(Ticket.status)
    return {
        "window_days": days, "mode": mode, "ai": llm.status(),
        "accounts": [{"tier": t, "role": r, "count": n} for t, r, n in db.execute(users)],
        "ai_usage": sorted(by_route, key=lambda x: -x["calls"]),
        "totals": {k: sum(x[k] for x in by_route) for k in ("calls", "in_tokens", "out_tokens", "errors", "cost_usd")},
        "features": {
            "match_reports": db.scalar(select(func.count()).select_from(MatchReport).where(MatchReport.created_at >= since)),
            "interviews": db.scalar(select(func.count()).select_from(InterviewSession).where(InterviewSession.started_at >= since)),
            "jobs_ranked": db.scalar(select(func.count()).select_from(JobRanking).where(JobRanking.created_at >= since)),
        },
        "tickets": dict(db.execute(tickets).all()),
    }


@router.get("/accounts")
def accounts(days: int = Query(30, ge=1, le=365), mode: Mode = "all", db: Session = Depends(get_db),
             v: Viewer = Depends(require_staff)):
    flush_all()  # include rows still queued by the background writers
    since = _since(days)
    usage = (select(LlmCall.user_id, func.count().label("calls"),
                    func.sum(LlmCall.input_tokens + LlmCall.output_tokens).label("tokens"),
                    func.sum(LlmCall.cost_usd).label("cost"), func.max(LlmCall.created_at).label("last"))
             .where(LlmCall.created_at >= since).group_by(LlmCall.user_id).subquery())
    open_t = (select(Ticket.user_id, func.count().label("open"))
              .where(Ticket.status != "resolved").group_by(Ticket.user_id).subquery())
    q = _mode(select(User, usage.c.calls, usage.c.tokens, usage.c.cost, usage.c.last, open_t.c.open)
              .outerjoin(usage, usage.c.user_id == User.id).outerjoin(open_t, open_t.c.user_id == User.id)
              .where(User.kind == "user"), User.origin, mode)
    rows = [{"username": u.username, "tier": u.tier, "role": u.role, "origin": u.origin, "created_at": u.created_at,
             "ai_calls": calls or 0, "tokens": int(tok or 0), "cost_usd": round(float(cost or 0), 4),
             "last_active": last, "open_tickets": op or 0}
            for u, calls, tok, cost, last, op in db.execute(q)]
    return sorted(rows, key=lambda r: (-r["open_tickets"], -r["ai_calls"]))


@router.get("/tickets")
def tickets(status: Literal["open", "in_review", "resolved", "active", "all"] = "active", mode: Mode = "all",
            db: Session = Depends(get_db), v: Viewer = Depends(require_staff)):
    q = select(Ticket, User.username).join(User, User.id == Ticket.user_id)
    if status == "active":
        q = q.where(Ticket.status != "resolved")
    elif status != "all":
        q = q.where(Ticket.status == status)
    q = _mode(q, Ticket.origin, mode).order_by(Ticket.priority.desc(), Ticket.created_at)  # triage order
    return [_ticket(t, name) for t, name in db.execute(q)]


@router.get("/tickets/{tid}")
def ticket(tid: str, db: Session = Depends(get_db), v: Viewer = Depends(require_staff)):
    t = db.get(Ticket, tid)
    if not t:
        raise HTTPException(404, "Ticket not found.")
    return _ticket(t, db.get(User, t.user_id).username, full=True)


class TicketUpdate(BaseModel):
    status: Literal["in_review", "resolved", "open"]
    resolution: str = Field("", max_length=2000)


@router.post("/tickets/{tid}")
def update_ticket(tid: str, body: TicketUpdate, db: Session = Depends(get_db), v: Viewer = Depends(require_staff)):
    """The approval gate: only a staff action changes a ticket's state, and resolving needs a written note."""
    t = db.get(Ticket, tid)
    if not t:
        raise HTTPException(404, "Ticket not found.")
    if body.status == "resolved" and len(body.resolution.strip()) < 10:
        raise HTTPException(422, "Write a short resolution note (what was done) before resolving.")
    t.status, t.updated_at = body.status, utcnow()
    if body.status == "resolved":
        t.resolution, t.resolved_by, t.resolved_at = body.resolution.strip(), v.user.username, utcnow()
    elif body.resolution:
        t.resolution = body.resolution.strip()
    return _ticket(t, db.get(User, t.user_id).username)


@router.get("/reports")
def reports(days: int = Query(14, ge=1, le=90), mode: Mode = "all", db: Session = Depends(get_db),
            v: Viewer = Depends(require_staff)):
    flush_all()  # include rows still queued by the background writers
    """Daily AI usage series + ticket resolution stats (the monitoring view)."""
    since = _since(days)
    day = func.date(LlmCall.created_at)
    series = _mode(select(day, LlmCall.provider, func.count(), func.sum(cast(LlmCall.ok.is_(False), Integer)))
                   .where(LlmCall.created_at >= since), LlmCall.mode, mode).group_by(day, LlmCall.provider).order_by(day)
    done = list(db.scalars(_mode(select(Ticket).where(Ticket.resolved_at.is_not(None), Ticket.created_at >= since),
                                 Ticket.origin, mode)))
    hours = [(t.resolved_at - t.created_at).total_seconds() / 3600 for t in done]
    by_cat = _mode(select(Ticket.category, Ticket.status, func.count()).where(Ticket.created_at >= since),
                   Ticket.origin, mode).group_by(Ticket.category, Ticket.status)
    return {
        "daily": [{"day": str(d), "provider": p, "calls": n, "errors": int(e or 0)} for d, p, n, e in db.execute(series)],
        "resolution": {"resolved": len(done), "median_hours": round(median(hours), 1) if hours else None,
                       "by_ai_triage": sum(t.triage_by == "ai" for t in done)},
        "by_category": [{"category": c, "status": s, "count": n} for c, s, n in db.execute(by_cat)],
    }


def _trace(t: AgentTrace, username: str | None, full: bool = False) -> dict:
    d = {"id": t.id, "user": username, "route": t.route, "provider": t.provider, "mode": t.mode, "ok": t.ok,
         "steps": len(t.steps or []), "max_steps": t.max_steps, "created_at": t.created_at,
         "tools": [s.get("tool") for s in (t.steps or [])]}
    if full:
        d["timeline"], d["final"] = t.steps, t.final
    return d


@router.get("/traces")
def traces(limit: int = Query(30, ge=1, le=200), mode: Mode = "all", db: Session = Depends(get_db),
           v: Viewer = Depends(require_staff)):
    """Grader view: recent agent runs, newest first."""
    flush_all()
    q = _mode(select(AgentTrace, User.username).outerjoin(User, User.id == AgentTrace.user_id), AgentTrace.mode, mode)
    return [_trace(t, name) for t, name in db.execute(q.order_by(AgentTrace.created_at.desc()).limit(limit))]


@router.get("/traces/{tid}")
def trace(tid: int, db: Session = Depends(get_db), v: Viewer = Depends(require_staff)):
    t = db.get(AgentTrace, tid)
    if not t:
        raise HTTPException(404, "Trace not found.")
    u = db.get(User, t.user_id) if t.user_id else None
    return _trace(t, u.username if u else None, full=True)
