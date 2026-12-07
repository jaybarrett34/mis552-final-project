"""Synthetic demo data: student accounts with their own resumes and targets, plus a few queued tickets so the
staff panel has something to triage on first launch. Idempotent; used by scripts/demo.py and tests."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import Profile, Resume, Ticket, User

STUDENTS = Path(__file__).resolve().parents[1] / "content" / "synthetic" / "students.json"

SAMPLE_TICKETS = [
    ("maya", "offer", ["offer-deadline"], 4, 3, "Offer from Saguaro Analytics expires tomorrow; wants help asking for an extension.",
     [{"me": True, "text": "my offer from saguaro analytics expires tomorrow and I'm still waiting on another interview, what do I do"}]),
    ("lena", "human", ["asks-for-human"], 2, 4, "Psychology student unsure whether to target UX research or data roles; wants an advisor session.",
     [{"me": True, "text": "can I talk to an advisor about whether UX research or data analytics fits me better"}]),
    ("sam", "stuck", ["bot-could-not-help"], 2, 5, "Help bot could not answer twice; resume has no metrics and student seems unsure where to start.",
     [{"me": True, "text": "how do I make my resume better"}, {"me": False, "text": "The help articles don't cover that."},
      {"me": True, "text": "how do I make my resume better"}]),
]


def seed(db: Session) -> dict[str, int]:
    from app.help.escalation import Triage, priority
    from app.resume.service import ingest

    made = {"students": 0, "tickets": 0}
    for s in json.loads(STUDENTS.read_text()):
        u = db.scalar(select(User).where(User.username == s["username"]))
        if not u:
            continue
        mine = db.scalar(select(Resume).where(Resume.user_id == u.id, Resume.filename == f"{s['username']}_resume.txt"))
        if not mine:  # replace the generic sample resume with this student's own
            db.execute(delete(Resume).where(Resume.user_id == u.id))
            ingest(db, u.id, s["resume"], "paste", f"{s['username']}_resume.txt")
            for p in db.scalars(select(Profile).where(Profile.user_id == u.id)):
                if p.is_active:
                    p.role_family, p.label = s["role_family"], s["role_family"].title()
            made["students"] += 1
    from app.jobs import sources

    for src in sources.active():  # load the synthetic job set up front so the feed isn't empty
        src.ensure(db)
    if not db.scalar(select(Ticket.id).limit(1)):
        for name, cat, rules, urg, coach, summary, transcript in SAMPLE_TICKETS:
            u = db.scalar(select(User).where(User.username == name))
            if u:
                t = Triage(category=cat, urgency=urg, coaching_need=coach, summary=summary)
                db.add(Ticket(user_id=u.id, category=cat, rules=rules, urgency=urg, coaching_need=coach,
                              priority=priority(t), summary=summary, triage_by="rules", transcript=transcript))
                made["tickets"] += 1
    db.commit()
    return made
