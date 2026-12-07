"""Resume upload/paste and the match endpoint (SSE)."""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db, session_scope
from app.governance import safeguards
from app.match import ai as match_ai
from app.match import keyword as kw
from app.models import Job, MatchReport, Resume
from app.profiles import active_profile_id, scoped
from app.resume import cv
from app.resume import service as resumes
from app.resume.parse import extract_text, normalize
from app.security import ratelimit
from app.security.identity import Viewer, get_viewer, require_user
from app.sse import progress, stream

router = APIRouter(prefix="/api", tags=["resume"])


def _resume_out(r: Resume) -> dict:
    return {"id": r.id, "source": r.source, "filename": r.filename, "createdAt": r.created_at,
            "sections": sorted(k for k in (r.sections or {}) if k != "header"), "words": len(r.text.split()),
            "embedded": r.embedded, "preview": r.text[:600]}


@router.post("/resumes")
async def upload_resume(
    request: Request,
    file: UploadFile | None = File(None),
    text: str | None = Form(None),
    v: Viewer = Depends(require_user),
    db: Session = Depends(get_db),
):
    ratelimit.hit(request, "resume.ingest", v.tier, v.user_id)
    s = get_settings()
    if file is not None:
        data = await file.read(s.max_upload_mb * 1024 * 1024 + 1)
        if len(data) > s.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"Max file size is {s.max_upload_mb} MB.")
        body, source, name = extract_text(data, file.filename), "upload", file.filename
    elif text:
        body, source, name = normalize(text), "paste", None
    else:
        raise HTTPException(422, "Upload a file or paste your resume text.")
    r = resumes.ingest(db, v.user_id, body, source, name)
    return _resume_out(r)


@router.get("/resumes")
def list_resumes(db: Session = Depends(get_db), v: Viewer = Depends(get_viewer)):
    if not v.user_id:
        return []
    rows = db.scalars(select(Resume).where(Resume.user_id == v.user_id).order_by(Resume.created_at.desc()).limit(10))
    return [_resume_out(r) for r in rows]


@router.delete("/resumes/{rid}")
def delete_resume(rid: str, db: Session = Depends(get_db), v: Viewer = Depends(get_viewer)):
    db.delete(resumes.get_owned(db, v.user_id, rid))
    return {"ok": True}


class EntryIn(BaseModel):
    title: str = Field(min_length=2, max_length=100)
    org: str = Field("", max_length=100)
    dates: str = Field("", max_length=60)
    details: str = Field(min_length=10, max_length=4000)


@router.get("/cv")
def get_cv(db: Session = Depends(get_db), v: Viewer = Depends(get_viewer)):
    """Everything in the user's CV: uploaded/pasted resumes and added experience entries."""
    c = cv.load(db, v.user_id)
    return {"items": [{"id": d.id, "kind": "entry" if d.source == "entry" else "resume",
                       "label": d.filename or ("Pasted resume" if d.source == "paste" else "Resume"),
                       "words": len(d.text.split()), "createdAt": d.created_at} for d in c.docs],
            "words": len(c.text.split())}


@router.post("/cv/entries")
def add_entry(body: EntryIn, request: Request, v: Viewer = Depends(require_user), db: Session = Depends(get_db)):
    ratelimit.hit(request, "resume.ingest", v.tier, v.user_id)
    head = " · ".join(x for x in (body.title.strip(), body.org.strip(), body.dates.strip()) if x)
    lines = [ln.strip().lstrip("•-* ").strip() for ln in body.details.splitlines() if ln.strip()]
    text = f"EXPERIENCE\n{head}\n" + "\n".join(f"• {ln}" for ln in lines)
    r = resumes.ingest(db, v.user_id, text, "entry", head[:200])
    return _resume_out(r)


class MatchIn(BaseModel):
    resume_id: str | None = None
    jd_text: str | None = Field(None, max_length=80_000)
    job_id: str | None = None
    mode: str = "ai-fitness"  # ai-fitness|keyword (ai silently downgrades for non-Pro)


@router.post("/resume/match")
def match(body: MatchIn, request: Request, v: Viewer = Depends(require_user), db: Session = Depends(get_db)):
    ratelimit.hit(request, "resume.match", v.tier, v.user_id)
    s = get_settings()
    r = resumes.get_owned(db, v.user_id, body.resume_id) if body.resume_id else resumes.latest(db, v.user_id)
    if not r:
        raise HTTPException(422, "Upload or paste your resume first.")
    jd = (body.jd_text or "").strip()
    if not jd and body.job_id:
        job = db.get(Job, body.job_id)
        jd = f"{job.title} at {job.company}.\n{job.description}" if job else ""
    words = jd.split()
    if len(words) < 30:
        raise HTTPException(422, "Paste the full job description (at least 30 words).")
    trimmed = len(words) > s.max_jd_words
    jd = " ".join(words[: s.max_jd_words]) if trimmed else jd
    use_ai = body.mode == "ai-fitness" and v.can("resume.ai")
    if use_ai:
        resumes.ensure_embedded(db, r)
    # Evidence comes from the whole CV, so experience added elsewhere still counts as "have"/"implied".
    chunks = cv.load(db, v.user_id, embed=use_ai).chunks if use_ai else resumes.chunks_of(db, r)
    db.commit()  # the stream runs after this request's session closes
    uid, rid, job_id, pid = v.user_id, r.id, body.job_id, active_profile_id(db, v.user_id)
    privacy = safeguards.redact(r.text).redactions  # what every AI step strips from this resume (app/ai/llm.py)

    def events() -> Iterator[dict]:
        if trimmed:
            yield {"type": "notice", "message": f"Job description trimmed to {s.max_jd_words} words."}
        if use_ai:
            source = match_ai.run(r, chunks, jd, uid)
        else:
            source = iter([progress("keywords", "Matching keywords", 50), {"type": "result", **kw.keyword_report(r.text, jd)}])
        for ev in source:
            if ev["type"] == "result":
                report = {k: val for k, val in ev.items() if k != "type"}
                if use_ai and privacy:
                    report["privacy"] = {"redacted": privacy, "note": f"Removed {safeguards.describe(privacy)} before AI review."}
                with session_scope() as db2:
                    row = MatchReport(user_id=uid, profile_id=pid, resume_id=rid, job_id=job_id, jd_text=jd, mode=report["mode"],
                                      match_pct=report["matchPct"], report=report)
                    db2.add(row)
                    db2.flush()
                    ev = {"type": "result", **report, "reportId": row.id}  # includes the privacy note
            yield ev

    return stream(events())


@router.get("/resume/reports/latest")
def latest_report(db: Session = Depends(get_db), v: Viewer = Depends(get_viewer)):
    if not v.user_id:
        return None
    pid = active_profile_id(db, v.user_id)
    rep = db.scalar(select(MatchReport).where(scoped(MatchReport, v.user_id, pid))
                    .order_by(MatchReport.created_at.desc()).limit(1))
    if not rep:
        return None
    res = db.get(Resume, rep.resume_id)
    return {"id": rep.id, "createdAt": rep.created_at, "jobId": rep.job_id, "jdText": rep.jd_text,
            "resumeId": rep.resume_id, "resumeName": (res.filename if res else None) or "Saved resume", **rep.report}


@router.get("/resume/reports/{rep_id}")
def get_report(rep_id: str, db: Session = Depends(get_db), v: Viewer = Depends(get_viewer)):
    rep = db.get(MatchReport, rep_id) if v.user_id else None
    if not rep or rep.user_id != v.user_id:
        raise HTTPException(404, "Report not found.")
    return {"id": rep.id, "createdAt": rep.created_at, "jobId": rep.job_id, **rep.report}
