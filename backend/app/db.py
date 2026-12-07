"""Engine + session. SQLite locally, Postgres (Neon) in prod. Tables are created on first use."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # naive UTC, portable across SQLite/Postgres


def _make_engine():
    url = get_settings().db_url
    if url.startswith("sqlite"):
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(eng, "connect")
        def _fk_on(dbapi_conn, _):  # enforce ON DELETE CASCADE in SQLite
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        return eng
    # Serverless: no long-lived pool; Neon's pooler handles connection reuse.
    return create_engine(url, poolclass=NullPool, pool_pre_ping=True)


engine = _make_engine()
SessionLocal = sessionmaker(engine, expire_on_commit=False, autoflush=False)
_ready = False


def init_db() -> None:
    global _ready
    if not _ready:
        from app import models  # noqa: F401 - registers tables

        Base.metadata.create_all(engine)
        _add_missing_columns()
        _seed_accounts()
        _ready = True


def _add_missing_columns() -> None:
    """create_all never alters existing tables; add new nullable/defaulted columns so old local DBs keep working."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                ddl = f'ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}'
                if isinstance(default, bool):
                    ddl += f" DEFAULT {'TRUE' if default else 'FALSE'}"
                elif isinstance(default, int | float):
                    ddl += f" DEFAULT {default}"
                elif isinstance(default, str):
                    ddl += f" DEFAULT '{default}'"
                conn.execute(text(ddl))


def _seed_accounts() -> None:
    """Create the configured username/password accounts if missing (idempotent)."""
    from sqlalchemy import select

    from app.models import User
    from app.security.passwords import hash_password

    spec = [(x.split(":") + ["user"])[:4] for x in get_settings().seed_accounts.split(",") if x.count(":") in (2, 3)]
    with SessionLocal() as db:  # always runs: team accounts sync even when the shared seeds are turned off
        for username, password, tier, role in spec:
            existing = db.scalar(select(User).where(User.username == username))
            if existing:  # shared demo accounts are pinned to their plan on every start
                existing.role = "staff" if role == "staff" else "user"
                existing.tier = "pro" if tier == "pro" else "free"
                existing.tier_source = "admin" if tier == "pro" else "none"
                continue
            if not existing:
                pro = tier == "pro"
                u = User(kind="user", username=username, name=username, password_hash=hash_password(password),
                         tier="pro" if pro else "free", tier_source="admin" if pro else "none",
                         role="staff" if role == "staff" else "user", origin=get_settings().run_mode)
                db.add(u)
                db.flush()
                _seed_resume(db, u.id)
                _seed_profiles(db, u.id)
        _sync_team_accounts(db)
        db.commit()


def _sync_team_accounts(db: Session) -> None:
    """TEAM_ACCOUNTS (Vercel env, Sensitive): create or update each team account from its scrypt hash.
    The environment is the source of truth, so rotating a hash in the dashboard rotates the password."""
    import logging

    from sqlalchemy import select

    from app.config import parse_team_accounts
    from app.models import User

    entries, skipped = parse_team_accounts(get_settings().team_accounts)
    if skipped:  # malformed entries are ignored (never a plain-text password); say which, without the hash
        logging.getLogger("vfj.db").warning("TEAM_ACCOUNTS: skipped malformed entries: %s", ", ".join(skipped))
    if entries:
        logging.getLogger("vfj.db").info("TEAM_ACCOUNTS: syncing %s", ", ".join(e[0] for e in entries))
    for username, pw_hash, tier in entries:
        u = db.scalar(select(User).where(User.username == username))
        if not u:
            u = User(kind="user", username=username, name=username)
            db.add(u)
            db.flush()
            _seed_profiles(db, u.id)
        u.password_hash = pw_hash
        u.tier, u.tier_source = ("pro", "admin") if tier == "pro" else ("free", "none")


def _seed_profiles(db: Session, user_id: str) -> None:
    from app.models import Profile

    for i, (label, role, locs, jtype, grad) in enumerate([
        ("Data & research", "data analyst", ["Northeast US"], "Full-time", "New grad 2027"),
        ("Product analyst", "product analyst", ["Remote", "Hybrid"], "Full-time", ""),
        ("UX research", "ux research intern", [], "Internship", "Summer 2027"),
    ]):
        db.add(Profile(user_id=user_id, label=label, role_family=role, locations=locs, job_type=jtype,
                       grad_date=grad, is_active=i == 0))


def _seed_resume(db: Session, user_id: str) -> None:
    """Give seeded accounts a sample resume so ranking/interviews work on first login.
    Structure only — embeddings are created lazily on first AI use (no API calls at startup)."""
    import hashlib
    from pathlib import Path

    from app.models import Resume, ResumeChunk
    from app.resume.structure import chunk, split_sections

    text = (Path(__file__).resolve().parents[1] / "content" / "sample_resume.txt").read_text().strip()
    sections = split_sections(text)
    r = Resume(user_id=user_id, source="paste", filename="Sample_Resume_2027.pdf", text=text, sections=sections,
               sha256=hashlib.sha256(text.encode()).hexdigest())
    db.add(r)
    db.flush()
    db.add_all(ResumeChunk(resume_id=r.id, user_id=user_id, kind=c.kind, section=c.section, text=c.text)
               for c in chunk(sections))


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, committed on success."""
    init_db()
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """For code outside a request (cron, scripts, streaming generators)."""
    init_db()
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
