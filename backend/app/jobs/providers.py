"""Job sources. Each provider maps a public API to NormJob. Hosts are fixed (no user-supplied
URLs → no SSRF). Add a source by writing one function and listing it in PROVIDERS."""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

import httpx

log = logging.getLogger("vfj.jobs")
UA = {"User-Agent": "Mozilla/5.0 (VFJ career coach)"}
TIMEOUT = httpx.Timeout(6.0, connect=3.0)


@dataclass
class NormJob:
    source: str
    external_id: str
    title: str
    company: str
    loc: str = ""
    type: str = ""
    mode: str = ""
    remote: bool = False
    posted_at: datetime | None = None
    url: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"{self.source}:{self.external_id}"[:64]

    @property
    def snippet(self) -> str:
        return self.description[:280].rsplit(" ", 1)[0] + "…" if len(self.description) > 280 else self.description


def strip_html(s: str | None) -> str:
    s = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", s or "", flags=re.I)
    s = re.sub(r"<li[^>]*>", "• ", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()


def _dt(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def classify(title: str, raw_type: str = "", loc: str = "", desc: str = "") -> tuple[str, str, bool]:
    t = f"{title} {raw_type}".lower()
    jtype = ("Internship" if re.search(r"intern|co-?op", t) else "Part-time" if "part" in t
             else "Contract" if re.search(r"contract|temporary|freelance", t) else "Full-time")
    where = f"{loc} {raw_type}".lower()
    remote = "remote" in where or "anywhere" in where
    mode = "Remote" if remote else "Hybrid" if "hybrid" in f"{where} {desc[:800].lower()}" else "On-site"
    return jtype, mode, remote


def _match(q: str, *fields: str) -> bool:
    words = [w for w in re.findall(r"[a-z0-9+#]+", q.lower()) if len(w) > 1]
    hay = " ".join(fields).lower()
    return all(w in hay for w in words) if words else True


# ── live sources ─────────────────────────────────────────────────────────────
# The app searches the SimplifyJobs index (app/jobs/simplify.py), cached in the database. Live APIs are an
# optional extension point: add `def source(client, q) -> list[NormJob]` and register it in PROVIDERS.

Provider = Callable[[httpx.Client, str], list[NormJob]]
PROVIDERS: dict[str, Provider] = {}
SOURCE_LABEL = {"simplify": "Simplify", "synthetic": "VFJ synthetic set"}
