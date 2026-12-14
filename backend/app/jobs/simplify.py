"""SimplifyJobs GitHub lists (Summer internships + New-Grad positions): free, keyless, student-focused.
Each repo publishes .github/scripts/listings.json (~13 MB). We sync the ACTIVE listings into the jobs
table (daily cron + first request after STALE_HOURS) and prune listings that closed and search them locally — instant, no quota. Listings have no job
description, so the snippet is built from category / degrees / sponsorship.
Source: https://github.com/SimplifyJobs — credited in the UI as "Simplify"."""

from __future__ import annotations

import ast
import logging
from datetime import UTC, datetime

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.jobs.providers import UA, classify
from app.models import Job

log = logging.getLogger("vfj.simplify")
FEEDS = {
    "Internship": "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
    "Full-time": "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
}
STALE_HOURS = 20


def _list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v]
    try:
        x = ast.literal_eval(v) if isinstance(v, str) and v.startswith("[") else v
        return [str(i) for i in x] if isinstance(x, list) else ([str(v)] if v else [])
    except (ValueError, SyntaxError):
        return [str(v)] if v else []


def _truthy(v) -> bool:
    return v is True or str(v).lower() == "true"


def to_row(item: dict, default_type: str) -> dict | None:
    if not (_truthy(item.get("active")) and _truthy(item.get("is_visible", True))):
        return None
    title, company = (item.get("title") or "").strip(), (item.get("company_name") or "").strip()
    if not title or not item.get("url"):
        return None
    locs = _list(item.get("locations"))
    loc = ", ".join(locs[:3]) + (f" +{len(locs) - 3}" if len(locs) > 3 else "")
    jt, mode, remote = classify(title, default_type, loc)
    jt = default_type if default_type == "Internship" or jt != "Internship" else jt
    try:
        posted = datetime.fromtimestamp(int(float(item.get("date_posted") or 0)), UTC).replace(tzinfo=None)
    except (ValueError, OverflowError):
        posted = None
    degrees, cat = _list(item.get("degrees")), item.get("category") or ""
    bits = [f"{cat} role" if cat else "", f"degrees: {', '.join(degrees)}" if degrees else "",
            f"sponsorship: {item.get('sponsorship')}" if item.get("sponsorship") else "", f"locations: {', '.join(locs)}"]
    desc = f"{title} at {company}. " + ". ".join(b for b in bits if b) + "."
    return {"id": f"simplify:{item['id']}"[:64], "source": "simplify", "title": title[:300], "company": company[:200],
            "loc": loc[:200], "type": jt, "mode": mode, "remote": remote, "posted_at": posted, "url": item["url"][:1000],
            "snippet": desc[:280], "description": desc, "tags": [t for t in (cat, *degrees[:2]) if t][:4], "fetched_at": utcnow()}


def sync(db: Session) -> int:
    """Upsert active listings in bulk (one existence query, then bulk insert/update)."""
    rows: dict[str, dict] = {}
    ok = 0
    with httpx.Client(timeout=httpx.Timeout(30, connect=5), headers=UA, follow_redirects=True) as c:
        for jtype, url in FEEDS.items():
            try:
                for item in c.get(url).raise_for_status().json():
                    r = to_row(item, jtype)
                    if r:
                        rows[r["id"]] = r
                ok += 1
            except Exception as e:  # one feed down shouldn't block the other
                log.warning("simplify feed failed (%s): %s", jtype, type(e).__name__)
    if not rows:
        return 0
    if ok == len(FEEDS):  # only prune on a complete read, so a feed outage never empties the table
        prune(db, set(rows))
    existing = set(db.scalars(select(Job.id).where(Job.source == "simplify")))
    new = [r for k, r in rows.items() if k not in existing]
    upd = [r for k, r in rows.items() if k in existing]
    if new:
        db.bulk_insert_mappings(Job, new)
    if upd:
        db.bulk_update_mappings(Job, upd)
    db.commit()
    log.info("simplify sync: %d new, %d updated", len(new), len(upd))
    return len(rows)


def prune(db: Session, active_ids: set[str]) -> int:
    """Drop Simplify postings that are no longer active upstream (closed or hidden), except ones a student
    saved. This is what keeps search, the scout agent and ranking on ACTIVE listings only."""
    from sqlalchemy import delete

    from app.models import SavedJob

    gone = [j for j in db.scalars(select(Job.id).where(Job.source == "simplify")) if j not in active_ids]
    if not gone:
        return 0
    saved = set(db.scalars(select(SavedJob.job_id).where(SavedJob.job_id.in_(gone))))
    drop = [j for j in gone if j not in saved]
    for i in range(0, len(drop), 500):
        db.execute(delete(Job).where(Job.id.in_(drop[i : i + 500])))
    log.info("simplify prune: %d closed listings removed, %d kept (saved)", len(drop), len(saved))
    return len(drop)


def ensure_fresh(db: Session) -> None:
    last = db.scalar(select(func.max(Job.fetched_at)).where(Job.source == "simplify"))
    if not last or (utcnow() - last).total_seconds() > STALE_HOURS * 3600:
        sync(db)


def search(db: Session, q: str, limit: int = 40) -> list[Job]:
    from app.jobs import repository

    return repository.search(db, q, ["simplify"], limit=limit)
