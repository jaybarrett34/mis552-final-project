"""Who is calling. Opaque session tokens in an httpOnly cookie; only their SHA-256 is stored.

- Anonymous visitors get a Viewer with no user row. A guest row is created lazily, the first
  time they *write* something (require_user), so crawlers don't fill the DB.
- Sign-in (password / magic link / Google) issues a new session and merges the guest's data.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db, utcnow
from app.models import (
    AuthSession,
    InterviewScore,
    InterviewSession,
    JobRanking,
    MatchReport,
    Profile,
    Resume,
    ResumeChunk,
    SavedJob,
    Subscription,
    User,
)
from app.security.entitlements import features_for


def cookie_name() -> str:
    """`__Host-` prefix in production: the browser only accepts it with Secure, Path=/ and no Domain,
    so a subdomain or a plain-HTTP page can never plant or overwrite it."""
    return "vfj_sid" if get_settings().is_dev else "__Host-vfj_sid"


SHORT_SESSION_HOURS = 12  # "stay logged in" off: browser-session cookie + 12h server-side limit


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Viewer:
    user: User | None
    tier: str  # guest|free|pro
    features: frozenset[str] = field(default_factory=frozenset)

    @property
    def user_id(self) -> str | None:
        return self.user.id if self.user else None

    @property
    def kind(self) -> str:
        return self.user.kind if self.user else "anon"

    def can(self, feature: str) -> bool:
        return feature in self.features


def tier_of(user: User | None) -> str:
    if user is None or user.kind == "guest":
        return "guest"
    return "pro" if user.tier == "pro" else "free"


def viewer_for(user: User | None) -> Viewer:
    t = tier_of(user)
    return Viewer(user=user, tier=t, features=features_for(t))


def _set_cookie(resp: Response, token: str, max_age_s: int | None) -> None:
    """httpOnly (scripts can't read it, so XSS can't steal it), SameSite=Lax (+ the Origin check in main.py
    for CSRF), Secure outside dev. max_age=None → a browser-session cookie that dies when the browser closes."""
    s = get_settings()
    resp.set_cookie(cookie_name(), token, max_age=max_age_s, httponly=True, samesite="lax", secure=not s.is_dev, path="/")


def clear_cookie(resp: Response) -> None:
    resp.delete_cookie(cookie_name(), path="/", secure=not get_settings().is_dev, httponly=True, samesite="lax")


def issue_session(db: Session, resp: Response, user: User, days: float | None = None, remember: bool = True) -> None:
    """New random 256-bit token per login (no session fixation); only its SHA-256 is stored, so a leaked
    database can't be replayed. remember=False → short server lifetime + non-persistent cookie."""
    s = get_settings()
    if remember:
        life = timedelta(days=days if days is not None else s.session_days)
        max_age = int(life.total_seconds())
    else:
        life, max_age = timedelta(hours=SHORT_SESSION_HOURS), None
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(token_hash=sha(token), user_id=user.id, expires_at=utcnow() + life))
    _set_cookie(resp, token, max_age)


def revoke_all(db: Session, user_id: str) -> int:
    """Sign out everywhere: every session token for this user stops working immediately."""
    from sqlalchemy import delete

    return db.execute(delete(AuthSession).where(AuthSession.user_id == user_id)).rowcount


def _load(db: Session, request: Request) -> User | None:
    token = request.cookies.get(cookie_name())
    if not token or len(token) > 100:
        return None
    sess = db.get(AuthSession, sha(token))
    if not sess or sess.expires_at < utcnow():
        return None
    user = db.get(User, sess.user_id)
    if user and user.expires_at and user.expires_at < utcnow():
        return None
    if user and user.tier == "pro" and user.tier_source in ("stub", "stripe"):
        from app.billing import reconcile

        reconcile(db, user)
    return user


def get_viewer(request: Request, db: Session = Depends(get_db)) -> Viewer:
    """Read-only identity. Never creates rows."""
    v = viewer_for(_load(db, request))
    request.state.viewer = v
    return v


def require_user(request: Request, response: Response, db: Session = Depends(get_db)) -> Viewer:
    """Identity with a DB row. Creates a guest (and its cookie) on first write."""
    user = _load(db, request)
    if user is None:
        s = get_settings()
        user = User(kind="guest", expires_at=utcnow() + timedelta(days=s.guest_days))
        db.add(user)
        db.flush()
        issue_session(db, response, user, days=s.guest_days)
    v = viewer_for(user)
    request.state.viewer = v
    return v


def require_account(viewer: Viewer = Depends(get_viewer)) -> Viewer:
    if viewer.tier == "guest":
        raise HTTPException(401, "Create a free account to use this.")
    return viewer


def require_staff(viewer: Viewer = Depends(get_viewer)) -> Viewer:
    """Career center staff only (User.role). Guests and students get 403, not a hint that the route exists."""
    if not viewer.user or viewer.user.kind != "user" or viewer.user.role != "staff":
        raise HTTPException(403, "Staff only.")
    return viewer


def require_feature(feature: str):
    """Dependency factory: 401 for guests, 402 when the tier lacks the feature."""

    from app.security.entitlements import FREE, PRO_LABELS

    pro_only = feature not in FREE
    label = PRO_LABELS.get(feature, "This")

    def dep(viewer: Viewer = Depends(get_viewer)) -> Viewer:
        if viewer.can(feature):
            return viewer
        if pro_only:  # Pro features say so to everyone; guests get told how to get there
            msg = f"{label} is a Pro feature."
            if viewer.tier == "guest":
                raise HTTPException(401, f"{msg} Create an account, then upgrade to Pro.")
            raise HTTPException(402, msg)
        raise HTTPException(401, "Create a free account to use this.")

    return dep


# Tables whose rows move from a guest to the account they sign into.
_MERGE = (Profile, Resume, ResumeChunk, MatchReport, JobRanking, InterviewSession, InterviewScore, Subscription)


def merge_guest(db: Session, guest_id: str | None, user: User) -> None:
    if not guest_id or guest_id == user.id:
        return
    guest = db.get(User, guest_id)
    if not guest or guest.kind != "guest":
        return
    for model in _MERGE:
        db.execute(update(model).where(model.user_id == guest_id).values(user_id=user.id))
    # saved_jobs has a composite PK; skip duplicates the account already has.
    have = {j for (j,) in db.query(SavedJob.job_id).filter(SavedJob.user_id == user.id)}
    for sj in db.query(SavedJob).filter(SavedJob.user_id == guest_id).all():
        if sj.job_id not in have:
            db.add(SavedJob(user_id=user.id, job_id=sj.job_id, created_at=sj.created_at))
    db.delete(guest)  # cascades its sessions + leftover saved_jobs


def current_guest_id(db: Session, request: Request) -> str | None:
    u = _load(db, request)
    return u.id if u and u.kind == "guest" else None


def revoke_current(db: Session, request: Request) -> None:
    token = request.cookies.get(cookie_name())
    if token:
        sess = db.get(AuthSession, sha(token))
        if sess:
            db.delete(sess)
