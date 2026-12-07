"""Provider-neutral AI contracts. Every feature talks to `app.ai.llm` (the facade); the facade talks to one
LLMProvider (Claude CLI, Gemini, or Replay) and one Embedder (local hashing or Gemini).

Adding a provider = subclass LLMProvider, implement the four calls, register it in llm.PROVIDERS."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

log = logging.getLogger("vfj.ai")
M = TypeVar("M", bound=BaseModel)


class AIUnavailable(RuntimeError):
    """No model could serve the request (quota, outage, not logged in, no recording). Callers degrade."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema of the arguments
    fn: Callable[..., Any]


@dataclass
class AgentResult:
    final: dict[str, Any] | None
    trace: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Call:
    """One request, as every provider sees it. `key()` identifies it for record/replay."""

    kind: str  # json|text|agent
    route: str
    prompt: str
    system: str | None = None
    user_id: str | None = None
    tier: str = "text"  # text (quality) | fast (cheap)
    max_tokens: int = 2048
    temperature: float = 0.3
    schema_name: str = ""

    def key(self) -> str:
        import hashlib

        raw = "\x1f".join([self.kind, self.route, self.schema_name, self.system or "", self.prompt])
        return hashlib.sha256(raw.encode()).hexdigest()[:32]


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def generate_json(self, schema: type[M], call: Call) -> M: ...

    @abstractmethod
    def generate_text(self, call: Call) -> str: ...

    def stream_text(self, call: Call) -> Iterator[str]:
        """Default: one chunk. Providers with real streaming override this."""
        yield self.generate_text(call)

    @abstractmethod
    def run_agent(self, call: Call, tools: list[Tool], final_tool: str, max_steps: int) -> AgentResult: ...

    def available(self) -> bool:
        return True


class Embedder(ABC):
    id: str = "base"
    dim: int = 0
    min_score: float = 0.25  # cosine below this = "not relevant evidence"; scales differ per embedder

    @abstractmethod
    def embed(self, texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]: ...


def run_tool(tools: dict[str, Tool], name: str, args: dict[str, Any]) -> Any:
    """Shared tool dispatch: unknown tools and tool errors go back to the model as data, never to the user."""
    tool = tools.get(name)
    if not tool:
        return {"error": f"unknown tool {name}"}
    try:
        return tool.fn(**args)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:300]}


def log_usage(*, provider: str, route: str, model: str, input_tokens: int = 0, output_tokens: int = 0,
              t0: float | None = None, ok: bool = True, user_id: str | None = None, cost_usd: float = 0.0) -> None:
    """Every provider logs through here so the admin panel sees one consistent ledger (tagged live vs demo)."""
    try:
        from app.config import get_settings
        from app.db import session_scope
        from app.models import LlmCall

        with session_scope() as db:
            db.add(LlmCall(
                user_id=user_id, route=route[:40], model=model[:60], provider=provider[:16],
                mode=get_settings().run_mode, input_tokens=input_tokens or 0, output_tokens=output_tokens or 0,
                ms=int((time.perf_counter() - t0) * 1000) if t0 else 0, ok=ok, cost_usd=cost_usd or 0.0,
            ))
    except Exception:  # usage logging must never break a request
        log.debug("usage log failed", exc_info=True)
