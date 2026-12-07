"""Resume ingest + lazy embedding. All reads are scoped to the owner."""

from __future__ import annotations

import hashlib
import logging

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.models import Resume, ResumeChunk
from app.rag.store import pack
from app.resume.structure import chunk, split_sections

log = logging.getLogger("vfj.resume")
MAX_CHARS = 30_000


def ingest(db: Session, user_id: str, text: str, source: str, filename: str | None = None) -> Resume:
    text = text.strip()[:MAX_CHARS]
    if len(text.split()) < (6 if source == "entry" else 40):
        raise HTTPException(422, "That resume looks too short — paste the full text.")
    digest = hashlib.sha256(text.encode()).hexdigest()
    existing = db.scalar(select(Resume).where(Resume.user_id == user_id, Resume.sha256 == digest))
    if existing:
        return existing
    sections = split_sections(text)
    r = Resume(user_id=user_id, source=source, filename=(filename or "")[:200] or None, text=text,
               sections=sections, sha256=digest)
    db.add(r)
    db.flush()
    db.add_all(ResumeChunk(resume_id=r.id, user_id=user_id, kind=c.kind, section=c.section, text=c.text)
               for c in chunk(sections))
    db.flush()
    # Embeddings are created lazily by the first AI step that needs them (match / rank / interview),
    # so adding a resume or experience entry is instant.
    return r


def ensure_embedded(db: Session, r: Resume) -> bool:
    dim = llm.embedder().dim
    rows = list(db.scalars(select(ResumeChunk).where(ResumeChunk.resume_id == r.id)))
    # Re-embed when chunks are missing vectors or were made by a different embedder (dimension differs).
    rows = [c for c in rows if not c.embedding or len(c.embedding) != dim * 4]
    if r.embedded and not rows:
        return True
    if not rows:
        r.embedded = True
        return True
    try:
        vecs = llm.embed([c.text for c in rows], task="RETRIEVAL_DOCUMENT", route="resume.embed")
    except llm.AIUnavailable:
        log.warning("embedding unavailable; resume %s left unembedded", r.id)
        return False
    for c, v in zip(rows, vecs, strict=True):
        c.embedding, c.norm = pack(v)
    r.embedded = True
    return True


def get_owned(db: Session, user_id: str | None, resume_id: str) -> Resume:
    r = db.get(Resume, resume_id) if user_id else None
    if not r or r.user_id != user_id:
        raise HTTPException(404, "Resume not found.")
    return r


def latest(db: Session, user_id: str | None) -> Resume | None:
    if not user_id:
        return None
    """Latest real resume (not a hand-added experience entry); falls back to any CV item."""
    q = select(Resume).where(Resume.user_id == user_id).order_by(Resume.created_at.desc()).limit(1)
    return db.scalar(q.where(Resume.source != "entry")) or db.scalar(q)


def chunks_of(db: Session, r: Resume) -> list[ResumeChunk]:
    return list(db.scalars(select(ResumeChunk).where(ResumeChunk.resume_id == r.id, ResumeChunk.user_id == r.user_id)))
