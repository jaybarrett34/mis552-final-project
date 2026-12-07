"""Where jobs come from. Every source only INGESTS into the `jobs` table; the table is the single source of
truth that search, the scout agent's search_jobs tool, ranking and matching all read from.

    JOB_SOURCES=synthetic          course/demo default: synthetic postings only (spec: synthetic data)
    JOB_SOURCES=simplify           live student lists (SimplifyJobs on GitHub)
    JOB_SOURCES=synthetic,simplify both

Add a source: subclass JobSource, implement ensure(), register it in REGISTRY."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import utcnow
from app.models import Job

SYNTHETIC = Path(__file__).resolve().parents[2] / "content" / "synthetic" / "jobs.json"


class JobSource(ABC):
    name: str
    label: str

    @abstractmethod
    def ensure(self, db: Session) -> None:
        """Make sure this source's postings are present and fresh in the jobs table."""


class SyntheticSource(JobSource):
    name, label = "synthetic", "VFJ synthetic set"

    def __init__(self, path: Path = SYNTHETIC):
        self.path = path
        self._synced_hash = ""

    def ensure(self, db: Session) -> None:
        raw = self.path.read_text()
        h = hashlib.sha256(raw.encode()).hexdigest()
        if h == self._synced_hash:
            return
        items = json.loads(raw)
        have = set(db.scalars(select(Job.id).where(Job.source == self.name)))
        now = utcnow()
        for i, it in enumerate(items):
            jid = f"{self.name}:{it['id']}"
            row = db.get(Job, jid) if jid in have else Job(id=jid)
            row.source, row.title, row.company, row.loc = self.name, it["title"], it["company"], it["loc"]
            row.type, row.mode, row.remote = it["type"], it["mode"], it["mode"] == "Remote"
            row.description, row.tags, row.url = it["description"], it.get("tags", [])[:6], it.get("url", "")
            row.snippet = it["description"][:280].rsplit(" ", 1)[0] + "…"
            row.posted_at = now - timedelta(days=it.get("days_ago", i % 20))  # always "recent" relative to today
            row.fetched_at = now
            db.merge(row)
        db.flush()
        self._synced_hash = h


class SimplifySource(JobSource):
    name, label = "simplify", "Simplify"

    def ensure(self, db: Session) -> None:
        from app.jobs import simplify

        simplify.ensure_fresh(db)


REGISTRY: dict[str, JobSource] = {s.name: s for s in (SyntheticSource(), SimplifySource())}


def active() -> list[JobSource]:
    return [REGISTRY[n] for n in get_settings().sources if n in REGISTRY]


def labels() -> dict[str, str]:
    return {s.name: s.label for s in REGISTRY.values()}
