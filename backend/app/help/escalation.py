"""Help-chat escalation to career center staff (the TA's proposal feedback, and the Chapter 6 workflow).

    message ─► rules (deterministic: decide IF it escalates) ─► triage model (ranks HOW urgent) ─► staff queue
                                                                      └─ guardrail: never below the rule floor
    crisis ─► no model answer at all: fixed safety reply + top-priority ticket

The human-review boundary: the bot never resolves a ticket; only staff can, in the admin panel."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import llm
from app.config import get_settings
from app.db import utcnow
from app.governance import safeguards
from app.models import Ticket

Category = Literal["crisis", "harassment", "offer", "legal", "human", "account", "stuck", "injection"]


@dataclass(frozen=True)
class Rule:
    name: str
    category: str
    floor: int  # minimum urgency 1-5; the triage model can raise it, never lower it
    pattern: re.Pattern[str] | None = None
    blocks_ai: bool = False  # True: no model reply, fixed safety reply instead

    def fires(self, text: str) -> bool:
        return bool(self.pattern and self.pattern.search(text))


def _re(p: str) -> re.Pattern[str]:
    return re.compile(p, re.I)


RULES: tuple[Rule, ...] = (
    Rule("crisis-language", "crisis", 5, _re(r"suicid|kill (myself|me)|end (my|it all)|self[- ]?harm|want to die|hurt myself|no reason to live"), True),
    Rule("harassment-or-bias", "harassment", 4, _re(r"harass|discriminat|racist|sexist|retaliat|inappropriate (comment|question)|hostile (interviewer|recruiter|manager)")),
    Rule("offer-deadline", "offer", 3, _re(r"(offer|deadline)\b.{0,40}\b(today|tonight|tomorrow|expires?|24 ?h|48 ?h)|exploding offer|renege|negotiat\w* (my |the |an )?offer")),
    Rule("visa-or-legal", "legal", 3, _re(r"\bvisa\b|\bopt\b|\bcpt\b|h-?1b|sponsor(ship)?|non-?compete|background check|contract (clause|terms)")),
    Rule("asks-for-human", "human", 2, _re(r"(talk|speak|chat|meet) (to|with) (a |an )?(human|person|advisor|adviser|counselor|someone|staff)|real person|career (center|services)")),
    Rule("account-or-billing", "account", 2, _re(r"refund|charged|billing|can'?t log ?in|cannot log ?in|locked out|delete my (account|data)")),
)
INJECTION = Rule("prompt-injection", "injection", 2)
STUCK = Rule("bot-could-not-help", "stuck", 2)
_NO_ANSWER = _re(r"don'?t cover|isn'?t covered|not covered|having trouble|can only answer|not sure")

CRISIS_REPLY = (
    "I'm really sorry you're dealing with this. If you're thinking about harming yourself, please call or text 988 "
    "(Suicide & Crisis Lifeline, 24/7) or chat at 988lifeline.org. If you're in immediate danger, call 911. Your "
    "campus counseling center can also help. I've flagged this conversation for a career center staff member, who "
    "will reach out. You don't have to handle this alone."
)
INJECTION_REPLY = "I can only answer questions about using VFJ, and I can't change my instructions. What can I help you find?"


def evaluate(messages: list[dict], reply: str = "") -> list[Rule]:
    """Rules over the latest user message, plus conversation-level 'stuck' detection (`reply` = the bot's
    answer to that message, when already generated)."""
    last = messages[-1]["text"]
    hits = [r for r in RULES if r.fires(last)]
    if safeguards.injection(last):
        hits.append(INJECTION)
    bot = [m["text"] for m in messages if not m.get("me")] + ([reply] if reply else [])
    users = [m["text"].strip().lower() for m in messages if m.get("me")]
    if sum(bool(_NO_ANSWER.search(t)) for t in bot[-3:]) >= 2 or (len(users) >= 3 and len(set(users[-3:])) == 1):
        hits.append(STUCK)
    return hits


# ── triage (Chapter 3: labels, few-shot, JSON, guardrail) ─────────────────────

class Triage(BaseModel):
    category: Category
    urgency: int = Field(ge=1, le=5, description="1 = can wait a week, 5 = safety risk or same-day deadline")
    coaching_need: int = Field(ge=1, le=5, description="1 = quick answer, 5 = needs sustained 1:1 coaching")
    summary: str = Field(max_length=240, description="One sentence for the advisor, no personal details")


TRIAGE_SYSTEM = (
    "You triage student help requests for a university career center queue. Labels: crisis, harassment, offer, legal, "
    "human, account, stuck, injection. Urgency 1-5 (5 = safety risk or a same-day deadline). Coaching need 1-5 "
    "(5 = the student needs sustained one-on-one coaching). Write a one-sentence summary for the advisor without "
    f"personal details. {safeguards.DATA_RULE}\n\n"
    "EXAMPLES\n"
    'Conversation: "my offer from Bluebonnet expires tomorrow and I have another interview friday" -> '
    '{"category":"offer","urgency":4,"coaching_need":3,"summary":"Offer deadline tomorrow while another process is pending; needs negotiation/extension advice."}\n'
    'Conversation: "can I talk to an advisor about switching from bio to data science" -> '
    '{"category":"human","urgency":2,"coaching_need":4,"summary":"Career-change question (biology to data science); wants an advisor session."}\n'
    'Conversation: "the interviewer asked if I plan to have kids" -> '
    '{"category":"harassment","urgency":4,"coaching_need":2,"summary":"Possible illegal interview question about family plans; needs guidance on reporting."}'
)


def triage(messages: list[dict], hits: list[Rule], user_id: str | None) -> tuple[Triage, str]:
    """(triage, by). The model ranks; rules set the floor and the category when the model disagrees."""
    floor, rule_cat = max(r.floor for r in hits), max(hits, key=lambda r: r.floor).category
    convo = "\n".join(f"{'STUDENT' if m.get('me') else 'BOT'}: {m['text']}" for m in messages[-8:])
    try:
        t = llm.generate_json(Triage, safeguards.as_data("help-chat", convo), system=TRIAGE_SYSTEM,
                              route="help.triage", user_id=user_id, tier="fast", temperature=0.0)
        by = "ai"
    except llm.AIUnavailable:
        t = Triage(category=rule_cat, urgency=floor, coaching_need=2,
                   summary=f"Escalated by rule: {', '.join(r.name for r in hits)}.")
        by = "rules"
    if t.urgency < floor:  # guardrail: the model can't talk a rule-flagged case down
        t.urgency = floor
    if any(r.blocks_ai for r in hits):
        t.category = "crisis"
    return t, by


def priority(t: Triage) -> float:
    return round(0.65 * t.urgency + 0.35 * t.coaching_need + (2 if t.category == "crisis" else 0), 2)


def escalate(db: Session, user_id: str, messages: list[dict], hits: list[Rule]) -> Ticket:
    """Open a ticket, or update the user's open ticket in the same category (no duplicates per conversation)."""
    t, by = triage(messages, hits, user_id)
    transcript = [{"me": bool(m.get("me")), "text": safeguards.redact(m["text"]).text} for m in messages[-12:]]
    open_one = db.scalar(select(Ticket).where(Ticket.user_id == user_id, Ticket.category == t.category,
                                              Ticket.status != "resolved").order_by(Ticket.created_at.desc()).limit(1))
    tk = open_one or Ticket(user_id=user_id, category=t.category, origin=get_settings().run_mode)
    tk.rules = sorted({*(tk.rules or []), *(r.name for r in hits)})
    tk.urgency, tk.coaching_need, tk.summary, tk.triage_by = t.urgency, t.coaching_need, t.summary, by
    tk.priority, tk.transcript, tk.updated_at = priority(t), transcript, utcnow()
    if not open_one:
        db.add(tk)
    db.flush()
    return tk


def notice(tk: Ticket) -> dict:
    """What the help panel shows after an escalation."""
    when = "as soon as possible" if tk.urgency >= 4 else "within 1 business day" if tk.urgency == 3 else "within 2 business days"
    return {"type": "escalation", "ticket": tk.id[:8], "category": tk.category, "urgency": tk.urgency,
            "message": f"I've passed this to a career center advisor (ticket {tk.id[:8]}, {tk.category}). "
                       f"Someone will follow up {when}. You can see its status under Help."}
