"""Search over the jobs table (the source of truth). Used by the Jobs screen and by the scout agent's
search_jobs tool, so the UI and the agent always see the same postings."""

from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import Job

STOP = {"and", "or", "the", "for", "with", "in", "at", "a", "an", "of", "to", "job", "jobs", "role", "roles",
        "position", "near", "entry", "level"}


def _words(q: str) -> list[str]:
    return [w for w in q.lower().replace(",", " ").split() if len(w) > 1 and w not in STOP][:6]


def _hit(w: str):
    return or_(func.lower(Job.title).contains(w), func.lower(Job.company).contains(w),
               func.lower(Job.loc).contains(w), func.lower(Job.description).contains(w))


def score(j: Job, words: list[str]) -> int:
    """Title hits count 3, location/tag hits 2, company/description 1."""
    t, place, d = j.title.lower(), f"{j.loc} {' '.join(j.tags or [])}".lower(), f"{j.company} {j.description}".lower()
    return sum(3 if w in t else 2 if w in place else 1 if w in d else 0 for w in words)


def search(db: Session, q: str, sources: list[str], limit: int = 40, job_type: str = "", remote: bool | None = None) -> list[Job]:
    """All words must match; if that finds little, add the best partial matches. Newest first within a score."""
    words = _words(q)
    if not words or not sources:
        return []
    base = select(Job).where(Job.source.in_(sources))
    if job_type and job_type != "Any":
        base = base.where(Job.type == job_type)
    if remote is not None:
        base = base.where(Job.remote.is_(remote))
    strict = list(db.scalars(base.where(*[_hit(w) for w in words]).order_by(Job.posted_at.desc().nulls_last()).limit(limit)))
    if len(strict) >= 10 or len(words) == 1:
        return sorted(strict, key=lambda j: -score(j, words))
    pool = db.scalars(base.where(or_(*[_hit(w) for w in words])).order_by(Job.posted_at.desc().nulls_last()).limit(800))
    seen = {j.id for j in strict}
    partial = [j for j in pool if j.id not in seen and score(j, words) >= max(2, len(words) // 2)]
    return sorted(strict, key=lambda j: -score(j, words)) + sorted(partial, key=lambda j: -score(j, words))[: limit - len(strict)]


def brief(j: Job) -> dict:
    """Compact card for agent tools (keeps tool observations short)."""
    return {"id": j.id, "title": j.title, "company": j.company, "loc": j.loc, "type": j.type, "mode": j.mode,
            "tags": (j.tags or [])[:4]}
