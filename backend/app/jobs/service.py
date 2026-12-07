"""Search: fan out to providers in parallel, dedupe, cache, upsert into the shared jobs table.
No fake fallback: if every source fails or finds nothing, the result is empty and the UI says so."""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.jobs.providers import PROVIDERS, SOURCE_LABEL, TIMEOUT, UA, NormJob
from app.models import Job

log = logging.getLogger("vfj.jobs")
SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|head|director|manager|vp|chief|architect)\b", re.I)
STOP = {"and", "the", "for", "with", "job", "jobs", "role", "roles", "position"}
_CACHE: dict[str, tuple[float, list[str]]] = {}
TTL_S = 3600


def _ago(dt: datetime | None) -> str:
    if not dt:
        return ""
    d = utcnow() - dt
    if d < timedelta(hours=1):
        return f"{max(1, int(d.total_seconds() // 60))}m ago"
    if d < timedelta(days=1):
        return f"{int(d.total_seconds() // 3600)}h ago"
    if d < timedelta(days=14):
        return f"{d.days}d ago"
    return f"{d.days // 7}w ago"


def to_api(j: Job, saved: bool = False) -> dict:
    return {
        "id": j.id, "title": j.title, "company": j.company, "loc": j.loc, "type": j.type, "mode": j.mode,
        "remote": j.remote, "posted": _ago(j.posted_at), "postedAt": j.posted_at, "url": j.url,
        "snippet": j.snippet, "tags": j.tags, "source": SOURCE_LABEL.get(j.source, j.source),
        "fetchedAt": j.fetched_at, "saved": saved,
    }


def _upsert(db: Session, items: list[NormJob]) -> list[str]:
    ids = []
    for n in items:
        row = db.get(Job, n.id) or Job(id=n.id)
        row.source, row.title, row.company = n.source, n.title[:300], n.company[:200]
        row.loc, row.type, row.mode, row.remote = n.loc[:200], n.type, n.mode, n.remote
        row.posted_at, row.url, row.description = n.posted_at, n.url[:1000], n.description[:20_000]
        row.snippet, row.tags, row.fetched_at = n.snippet, [t for t in n.tags if t][:6], utcnow()
        db.merge(row)
        ids.append(n.id)
    return ids


def search(db: Session, q: str) -> tuple[list[Job], list[str]]:
    """Returns (jobs in posting order, sources that answered)."""
    q = " ".join(q.split())[:80]
    key = q.lower()
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < TTL_S:
        jobs = [j for j in (db.get(Job, i) for i in hit[1]) if j]
        if jobs:
            return jobs, sorted({j.source for j in jobs})

    from app.models import SearchHistory  # local import: avoid a cycle with models at import time

    recent_hit = db.scalar(select(SearchHistory).where(SearchHistory.q == q, SearchHistory.created_at > utcnow() - timedelta(hours=6))
                           .order_by(SearchHistory.created_at.desc()).limit(1))
    if recent_hit and recent_hit.job_ids:
        jobs = [j for j in (db.get(Job, i) for i in recent_hit.job_ids) if j]
        if jobs:
            _CACHE[key] = (time.time(), [j.id for j in jobs])
            return jobs, sorted({j.source for j in jobs})

    found: list[NormJob] = []
    ok: list[str] = []
    with httpx.Client(timeout=TIMEOUT, headers=UA, follow_redirects=True) as client, ThreadPoolExecutor(4) as ex:
        futs = {ex.submit(fn, client, q): name for name, fn in PROVIDERS.items()}
        for f in as_completed(futs, timeout=12):
            name = futs[f]
            try:
                items = f.result()
                found.extend(items)
                if items:
                    ok.append(name)
            except Exception as e:  # one source down never fails the search
                log.warning("provider %s failed: %s", name, type(e).__name__)

    # Ingest-on-demand sources (synthetic corpus, SimplifyJobs lists) → then search the jobs table itself.
    local = search_index(db, q)
    ok.extend(sorted({j.source for j in local}))

    words = [w for w in re.findall(r"[a-z0-9+#]+", q.lower()) if len(w) > 2 and w not in STOP]
    if words:  # loose upstream search (e.g. Remotive) → require a query word in the title
        found = [n for n in found if any(w in n.title.lower() for w in words)]
    seen, uniq = set(), []
    # Posting order, but senior/lead roles sink below entry-friendly ones (this is a student app).
    for n in sorted(found, key=lambda n: (bool(SENIOR.search(n.title)), -(n.posted_at.timestamp() if n.posted_at else 0))):
        k = (n.company.lower(), n.title.lower(), n.loc.lower())
        if k not in seen and n.title:
            seen.add(k)
            uniq.append(n)
    ids = _upsert(db, uniq[:40])
    db.flush()
    # Interleave: student-list roles first (most relevant to this audience), then live API results.
    ids = list(dict.fromkeys([j.id for j in local[:30]] + ids))[:60]
    _CACHE[key] = (time.time(), ids)
    return [j for j in (db.get(Job, i) for i in ids) if j], ok


def search_index(db: Session, q: str, limit: int = 40, job_type: str = "", remote: bool | None = None) -> list[Job]:
    """The jobs table is the source of truth: refresh the active sources, then search it. The scout agent's
    search_jobs tool calls this too, so the agent and the Jobs screen see the same postings."""
    from app.jobs import repository, sources

    names = []
    for src in sources.active():
        try:
            src.ensure(db)
            names.append(src.name)
        except Exception as e:  # one source down never fails the search
            log.warning("job source %s failed: %s", src.name, type(e).__name__)
    return repository.search(db, q, names, limit=limit, job_type=job_type, remote=remote)


def recent(db: Session, n: int = 8) -> list[Job]:
    """Most recently posted cached jobs (landing feed). Warms the cache with one real search if empty."""
    from app.config import get_settings

    live = select(Job).where(Job.source.in_(get_settings().sources)).order_by(Job.posted_at.desc().nulls_last()).limit(n)
    rows = list(db.scalars(live))
    if len(rows) < n:
        search(db, "internship")
        rows = list(db.scalars(live))
    return rows
