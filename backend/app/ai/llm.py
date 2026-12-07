"""The one AI entry point for the app. Features call these functions; this module picks the provider, runs
the Chapter 7 safeguards (PII redaction before any provider sees text), and wraps recording when enabled.

    LLM_PROVIDER = auto | claude | gemini | replay
      auto: replay in demo mode, else Claude CLI if installed, else Gemini if keys exist, else replay.
    EMBED_PROVIDER = auto | local | gemini   (auto: gemini only when the LLM provider is gemini)
    LLM_RECORD = true → every live result is saved for cached demo mode.

Voice interviews never go through here: the browser talks to Gemini Live with a server-minted token."""

from __future__ import annotations

import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

from app.ai.base import AgentResult, AIUnavailable, Call, Embedder, LLMProvider, M, Tool
from app.config import get_settings
from app.governance import safeguards

__all__ = ["AIUnavailable", "AgentResult", "Tool", "generate_json", "generate_text", "stream_text", "embed",
           "run_agent", "provider", "embedder", "status", "reset"]

RECORDINGS = Path(__file__).resolve().parents[2] / "demo" / "recordings"
_lock = threading.Lock()
_provider: LLMProvider | None = None
_embedder: Embedder | None = None
_store = None


def _resolve_name() -> str:
    s = get_settings()
    want = s.llm_provider
    if want != "auto":
        return want
    if s.run_mode == "demo":
        return "replay"
    if shutil.which(s.claude_bin):
        return "claude"
    return "gemini" if s.keys_for("TEXT") else "replay"


def _build(name: str) -> LLMProvider:
    global _store
    from app.ai.replay import RecordingProvider, RecordingStore, ReplayProvider

    _store = _store or RecordingStore(RECORDINGS)
    if name == "replay":
        return ReplayProvider(_store)
    if name == "claude":
        from app.ai.claude_cli import ClaudeCLIProvider

        inner: LLMProvider = ClaudeCLIProvider()
    elif name == "gemini":
        from app.ai.gemini import GeminiProvider

        inner = GeminiProvider()
    else:
        raise ValueError(f"unknown LLM_PROVIDER {name!r}")
    return RecordingProvider(inner, _store) if get_settings().llm_record else inner


def provider() -> LLMProvider:
    global _provider
    with _lock:
        if _provider is None:
            _provider = _build(_resolve_name())
        return _provider


def embedder() -> Embedder:
    global _embedder
    with _lock:
        if _embedder is None:
            s = get_settings()
            want = s.embed_provider
            if want == "auto":
                want = "gemini" if _resolve_name() == "gemini" else "local"
            if want == "gemini":
                from app.ai.gemini import GeminiEmbedder

                _embedder = GeminiEmbedder()
            else:
                from app.ai.embed_local import HashingEmbedder

                _embedder = HashingEmbedder()
        return _embedder


def reset() -> None:
    """Forget the chosen provider/embedder (tests, settings changes)."""
    global _provider, _embedder, _store
    with _lock:
        _provider = _embedder = _store = None


def status() -> dict:
    p, e = provider(), embedder()
    return {"provider": p.name, "available": p.available(), "embedder": e.id, "mode": get_settings().run_mode,
            "recordings": len(_store) if _store is not None else 0}


def _call(kind: str, prompt: str, *, route: str, system: str | None, user_id: str | None, tier: str,
          max_tokens: int, temperature: float, schema_name: str = "") -> Call:
    clean = safeguards.redact(prompt).text  # PII never reaches a provider (or a recording)
    return Call(kind=kind, route=route, prompt=clean, system=system, user_id=user_id, tier=tier,
                max_tokens=max_tokens, temperature=temperature, schema_name=schema_name)


# ── public API (same signatures the features already used) ───────────────────

def generate_json(schema: type[M], prompt: str, *, system: str | None = None, route: str, user_id: str | None = None,
                  max_tokens: int = 8192, temperature: float = 0.2, tier: str = "text") -> M:
    return provider().generate_json(schema, _call("json", prompt, route=route, system=system, user_id=user_id, tier=tier,
                                                  max_tokens=max_tokens, temperature=temperature,
                                                  schema_name=schema.__name__))


def generate_text(prompt: str, *, system: str | None = None, route: str, user_id: str | None = None,
                  max_tokens: int = 2048, temperature: float = 0.6, tier: str = "text") -> str:
    return provider().generate_text(_call("text", prompt, route=route, system=system, user_id=user_id, tier=tier,
                                          max_tokens=max_tokens, temperature=temperature))


def stream_text(prompt: str, *, system: str | None = None, route: str, user_id: str | None = None,
                max_tokens: int = 2048, temperature: float = 0.5, tier: str = "text") -> Iterator[str]:
    yield from provider().stream_text(_call("text", prompt, route=route, system=system, user_id=user_id, tier=tier,
                                            max_tokens=max_tokens, temperature=temperature))


def run_agent(*, system: str, prompt: str, tools: list[Tool], final_tool: str, route: str,
              user_id: str | None = None, max_steps: int = 8, tier: str = "text") -> AgentResult:
    from app.ai.base import TRACES
    from app.db import utcnow

    max_steps = min(max_steps, get_settings().agent_max_steps)  # global hard cap on every loop
    p = provider()
    res = p.run_agent(_call("agent", prompt, route=route, system=system, user_id=user_id, tier=tier,
                            max_tokens=8192, temperature=0.2), tools, final_tool, max_steps)
    # Every run is kept for the grader view: which tools the agent called, with what, and what came back.
    TRACES.add(user_id=user_id, route=route[:40], provider=p.name[:16], mode=get_settings().run_mode,
               max_steps=max_steps, steps=res.trace, final=res.final, ok=res.final is not None, created_at=utcnow())
    return res


def embed(texts: list[str], *, task: str = "RETRIEVAL_DOCUMENT", route: str = "embed") -> list[list[float]]:
    return embedder().embed([safeguards.redact(t).text for t in texts], task=task)
