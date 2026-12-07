"""Sign-in: username/password, email magic link, Google OAuth (when configured), logout."""

from __future__ import annotations

import secrets
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db, utcnow
from app.mailer import send
from app.models import LoginToken, User
from app.security import ratelimit
from app.security.identity import (
    clear_cookie,
    current_guest_id,
    get_viewer,
    issue_session,
    merge_guest,
    revoke_all,
    revoke_current,
    sha,
    viewer_for,
)
from app.security.passwords import hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _me(user: User) -> dict:
    v = viewer_for(user)
    return {"tier": v.tier, "kind": user.kind, "email": user.email, "role": user.role}


def _account_for_email(db: Session, email: str, name: str | None = None) -> User:
    email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    if not user:
        user = User(kind="user", email=email, name=(name or "")[:120] or None, tier="free")
        db.add(user)
        db.flush()
    return user


# ── email magic link ─────────────────────────────────────────────────────────


class EmailIn(BaseModel):
    email: EmailStr


@router.post("/email")
def email_start(body: EmailIn, request: Request, db: Session = Depends(get_db), viewer=Depends(get_viewer)):
    ratelimit.hit(request, "auth.email", viewer.tier, viewer.user_id)
    s = get_settings()
    token = secrets.token_urlsafe(32)
    db.add(LoginToken(token_hash=sha(token), purpose="magic", email=str(body.email).lower(),
                      guest_id=current_guest_id(db, request), expires_at=utcnow() + timedelta(minutes=15)))
    link = f"{s.app_origin}/api/auth/email/verify?{urlencode({'token': token})}"
    send(str(body.email), "Your VFJ sign-in link", "Click to sign in. The link expires in 15 minutes.", link)
    out = {"sent": True}
    if s.is_dev and not s.resend_api_key:
        out["dev_link"] = link  # local only: no email provider configured
    return out


@router.get("/email/verify")
def email_verify(token: str, db: Session = Depends(get_db)):
    s = get_settings()
    row = db.get(LoginToken, sha(token[:100]))
    if not row or row.purpose != "magic" or row.expires_at < utcnow():
        return RedirectResponse(f"{s.app_origin}/?login=expired", 303)
    db.delete(row)  # single use
    user = _account_for_email(db, row.email or "")
    merge_guest(db, row.guest_id, user)
    resp = RedirectResponse(f"{s.app_origin}/jobs?login=ok", 303)
    issue_session(db, resp, user)
    return resp


# ── Google OAuth (authorization code flow) ───────────────────────────────────


@router.get("/google/start")
def google_start(request: Request, db: Session = Depends(get_db)):
    s = get_settings()
    if not (s.auth_google_id and s.auth_google_secret):
        raise HTTPException(404, "Google sign-in is not configured.")
    state = secrets.token_urlsafe(24)
    db.add(LoginToken(token_hash=sha(state), purpose="oauth_state", guest_id=current_guest_id(db, request),
                      expires_at=utcnow() + timedelta(minutes=10)))
    q = urlencode({"client_id": s.auth_google_id, "redirect_uri": f"{s.app_origin}/api/auth/google/callback",
                   "response_type": "code", "scope": "openid email profile", "state": state, "prompt": "select_account"})
    return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{q}", 303)


@router.get("/google/callback")
def google_callback(code: str = "", state: str = "", db: Session = Depends(get_db)):
    s = get_settings()
    row = db.get(LoginToken, sha(state[:100])) if state else None
    if not code or not row or row.purpose != "oauth_state" or row.expires_at < utcnow():
        return RedirectResponse(f"{s.app_origin}/?login=failed", 303)
    db.delete(row)
    try:
        tok = httpx.post("https://oauth2.googleapis.com/token", timeout=10, data={
            "code": code, "client_id": s.auth_google_id, "client_secret": s.auth_google_secret,
            "redirect_uri": f"{s.app_origin}/api/auth/google/callback", "grant_type": "authorization_code"}).json()
        info = httpx.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=10,
                         headers={"Authorization": f"Bearer {tok['access_token']}"}).json()
    except Exception:
        return RedirectResponse(f"{s.app_origin}/?login=failed", 303)
    if not info.get("email") or not info.get("email_verified"):
        return RedirectResponse(f"{s.app_origin}/?login=unverified", 303)
    user = _account_for_email(db, info["email"], info.get("name"))
    merge_guest(db, row.guest_id, user)
    resp = RedirectResponse(f"{s.app_origin}/jobs?login=ok", 303)
    issue_session(db, resp, user)
    return resp


# ── username / password ──────────────────────────────────────────────────────


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=200)
    remember: bool = False  # "Stay logged in"


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db), viewer=Depends(get_viewer)):
    ratelimit.hit(request, "auth.login", viewer.tier, viewer.user_id)
    user = db.scalar(select(User).where(User.username == body.username.strip().lower()))
    if not verify_password(body.password, user.password_hash if user else None) or not user:
        raise HTTPException(401, "Wrong username or password.")
    merge_guest(db, current_guest_id(db, request), user)
    revoke_current(db, request)
    issue_session(db, response, user, remember=body.remember)
    return _me(user) | {"username": user.username}


class SignupIn(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=200)
    remember: bool = False


RESERVED = {"admin", "root", "support", "system", "vfj", "staff", "help", "billing", "api"}
COMMON = {"password", "password1", "12345678", "123456789", "1234567890", "qwerty123", "iloveyou", "letmein1",
          "11111111", "00000000", "abc12345", "password123", "welcome1", "admin123", "qwertyui", "sunshine"}


def _check_new_account(username: str, password: str) -> None:
    from app.config import get_settings

    if username in RESERVED or username in get_settings().managed_usernames():
        raise HTTPException(422, "That username is reserved. Pick another.")
    pw = password.lower()
    if pw in COMMON or username in pw or len(set(password)) < 4:
        raise HTTPException(422, "Pick a stronger password: 8+ characters, not common, and not containing your username.")


@router.post("/signup")
def signup(body: SignupIn, request: Request, response: Response, db: Session = Depends(get_db), viewer=Depends(get_viewer)):
    ratelimit.hit(request, "auth.login", viewer.tier, viewer.user_id)
    username = body.username.strip().lower()
    _check_new_account(username, body.password)
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, "That username is taken.")
    user = User(kind="user", username=username, name=username, password_hash=hash_password(body.password), tier="free")
    db.add(user)
    db.flush()
    merge_guest(db, current_guest_id(db, request), user)
    revoke_current(db, request)
    issue_session(db, response, user, remember=body.remember)
    return _me(user) | {"username": user.username}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    revoke_current(db, request)
    clear_cookie(response)
    return {"ok": True}


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=8, max_length=200)


@router.post("/password")
def change_password(body: PasswordIn, request: Request, response: Response, db: Session = Depends(get_db),
                    viewer=Depends(get_viewer)):
    """Change password: needs the current one; every other session is signed out, this one gets a fresh token."""
    ratelimit.hit(request, "auth.login", viewer.tier, viewer.user_id)
    user = viewer.user
    if not user or user.kind != "user" or not user.password_hash:
        raise HTTPException(401, "Log in first.")
    if _seeded_name(user.username):
        raise HTTPException(409, "This account's password is managed by your team admin.")
    if not verify_password(body.current, user.password_hash):
        raise HTTPException(403, "Your current password is incorrect.")
    pw = body.new.lower()
    if pw in COMMON or (user.username or "") in pw or len(set(body.new)) < 4 or body.new == body.current:
        raise HTTPException(422, "Pick a stronger new password: 8+ characters, not common, different from the old one.")
    db_user = db.get(User, user.id)
    db_user.password_hash = hash_password(body.new)
    revoke_all(db, user.id)
    issue_session(db, response, db_user, remember=True)
    return {"ok": True}


def _seeded_name(username: str | None) -> bool:
    from app.config import get_settings

    return bool(username) and username in get_settings().managed_usernames()


@router.post("/logout-all")
def logout_all(response: Response, db: Session = Depends(get_db), viewer=Depends(get_viewer)):
    """Sign out of every device (e.g. after using a shared computer)."""
    if not viewer.user_id:
        raise HTTPException(401, "You're not signed in.")
    n = revoke_all(db, viewer.user_id)
    clear_cookie(response)
    return {"ok": True, "sessions_ended": n}
