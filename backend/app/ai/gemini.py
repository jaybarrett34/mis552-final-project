"""Gemini provider (and the voice Live tokens): structured JSON, text, streaming, embeddings, a tool loop, Live tokens.

Every call goes through the key pool (TEXT / EMBED / LIVE), falls back to a secondary model on
404/5xx, logs token usage, and raises AIUnavailable when nothing works so callers can degrade.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.ai.base import AgentResult, AIUnavailable, Call, Embedder, LLMProvider, Tool, log_usage, run_tool
from app.ai.keypool import NoHealthyKeyError, get_pool, status_of
from app.config import get_settings

log = logging.getLogger("vfj.ai")
M = TypeVar("M", bound=BaseModel)

_clients: dict[tuple[str, str], genai.Client] = {}


def _client(key: str, api_version: str = "v1beta") -> genai.Client:
    ck = (key, api_version)
    if ck not in _clients:
        _clients[ck] = genai.Client(
            api_key=key,
            # No SDK retry + 25 s cap: on overload (503/504) move to the next model in the chain immediately.
            http_options=types.HttpOptions(
                api_version=api_version, timeout=25_000, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )
    return _clients[ck]


def _log_usage(route: str, model: str, resp: Any, t0: float, ok: bool, user_id: str | None) -> None:
    um = getattr(resp, "usage_metadata", None)
    log_usage(provider="gemini", route=route, model=model, t0=t0, ok=ok, user_id=user_id,
              input_tokens=getattr(um, "prompt_token_count", 0) or 0,
              output_tokens=(getattr(um, "candidates_token_count", 0) or 0) + (getattr(um, "thoughts_token_count", 0) or 0))


# Model circuit breaker: an overloaded model (503/504) is skipped for a while instead of costing
# a slow failure on every request; a 404 (retired / not offered to this project) is skipped for a day.
_model_down: dict[str, float] = {}
_DOWN_S = {404: 86_400, 500: 60, 502: 60, 503: 120, 504: 120}


def model_health() -> dict[str, int]:
    now = time.monotonic()
    return {m: int(u - now) for m, u in _model_down.items() if u > now}


def _with_fallback(purpose: str, models: list[str], fn: Callable[[genai.Client, str], Any]) -> tuple[Any, str]:
    pool = get_pool(purpose)
    chain = list(dict.fromkeys(m for m in models if m))
    now = time.monotonic()
    healthy = [m for m in chain if _model_down.get(m, 0) <= now]
    last: BaseException | None = None
    for model in healthy or chain[-1:]:  # if everything is "down", still try the last resort
        try:
            return pool.call(lambda key, m=model: fn(_client(key), m)), model
        except NoHealthyKeyError as e:
            raise AIUnavailable(str(e)) from e
        except Exception as e:  # noqa: BLE001
            code = status_of(e)
            if code in _DOWN_S or code is None:
                _model_down[model] = time.monotonic() + _DOWN_S.get(code, 30)
                log.warning("model %s failed (%s); trying fallback", model, code)
                last = e
                continue
            raise
    raise AIUnavailable(f"All models failed for {purpose}") from last


def _text_models(tier: str = "text") -> list[str]:
    return get_settings().models(tier)


def _cfg(system: str | None, max_tokens: int, temperature: float, **extra) -> types.GenerateContentConfig:
    return types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_tokens, temperature=temperature, **extra
    )


# ── public API ────────────────────────────────────────────────────────────────


def generate_json(
    schema: type[M],
    prompt: str,
    *,
    system: str | None = None,
    route: str,
    user_id: str | None = None,
    max_tokens: int = 8192,
    temperature: float = 0.2,
    tier: str = "text",
) -> M:
    """Structured output validated against a pydantic model."""
    t0 = time.perf_counter()
    cfg = _cfg(system, max_tokens, temperature, response_mime_type="application/json", response_schema=schema)
    resp, model = _with_fallback(
        "TEXT", _text_models(tier), lambda c, m: c.models.generate_content(model=m, contents=prompt, config=cfg)
    )
    _log_usage(route, model, resp, t0, True, user_id)
    try:
        return schema.model_validate_json(resp.text or "")
    except Exception as e:
        raise AIUnavailable(f"Model returned invalid JSON for {schema.__name__}") from e


def generate_text(
    prompt: str | list, *, system: str | None = None, route: str, user_id: str | None = None,
    max_tokens: int = 2048, temperature: float = 0.6, tier: str = "text",
) -> str:
    t0 = time.perf_counter()
    cfg = _cfg(system, max_tokens, temperature)
    resp, model = _with_fallback(
        "TEXT", _text_models(tier), lambda c, m: c.models.generate_content(model=m, contents=prompt, config=cfg)
    )
    _log_usage(route, model, resp, t0, True, user_id)
    return (resp.text or "").strip()


def stream_text(
    prompt: str | list, *, system: str | None = None, route: str, user_id: str | None = None,
    max_tokens: int = 2048, temperature: float = 0.5, tier: str = "text",
) -> Iterator[str]:
    """Yields text deltas. Key/model selection happens before the first chunk."""
    t0 = time.perf_counter()
    cfg = _cfg(system, max_tokens, temperature)
    stream, model = _with_fallback(
        "TEXT", _text_models(tier), lambda c, m: c.models.generate_content_stream(model=m, contents=prompt, config=cfg)
    )
    last = None
    for chunk in stream:
        last = chunk
        if chunk.text:
            yield chunk.text
    _log_usage(route, model, last, t0, True, user_id)


def embed(texts: list[str], *, task: str = "RETRIEVAL_DOCUMENT", route: str = "embed") -> list[list[float]]:
    """Embeds in batches of 100. task: RETRIEVAL_DOCUMENT | RETRIEVAL_QUERY | SEMANTIC_SIMILARITY."""
    s = get_settings()
    out: list[list[float]] = []
    cfg = types.EmbedContentConfig(task_type=task, output_dimensionality=s.gemini_embed_dim)
    for i in range(0, len(texts), 100):
        # One Content per text: gemini-embedding-2 merges a plain list of strings into ONE vector.
        batch = [types.Content(parts=[types.Part(text=t[:8000])]) for t in texts[i : i + 100]]
        t0 = time.perf_counter()
        resp, model = _with_fallback(
            "EMBED", [s.gemini_model_embed, "gemini-embedding-001"],
            lambda c, m, b=batch: c.models.embed_content(model=m, contents=b, config=cfg),
        )
        _log_usage(route, model, resp, t0, True, None)
        vecs = [list(e.values or []) for e in resp.embeddings or []]
        if len(vecs) != len(batch):
            raise AIUnavailable(f"embedding count mismatch ({len(vecs)} != {len(batch)})")
        out.extend(vecs)
    return out


# ── tool-calling agent loop ──────────────────────────────────────────────────


def run_agent(
    *, system: str, prompt: str, tools: list[Tool], final_tool: str, route: str,
    user_id: str | None = None, max_steps: int = 8, tier: str = "text",
) -> AgentResult:
    """Manual function-calling loop. The agent finishes by calling `final_tool`; its args are returned.
    Each step is recorded in `trace` (tool name, args, short result) for logging and the debrief."""
    decls = [
        types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
        for t in tools
    ]
    by_name = {t.name: t for t in tools}
    cfg = _cfg(
        system, 8192, 0.2,
        tools=[types.Tool(function_declarations=decls)],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )
    contents: list[types.Content] = [types.Content(role="user", parts=[types.Part.from_text(text=prompt)])]
    trace: list[dict[str, Any]] = []
    for step in range(max_steps):
        t0 = time.perf_counter()
        resp, model = _with_fallback(
            "TEXT", _text_models(tier), lambda c, m: c.models.generate_content(model=m, contents=contents, config=cfg)
        )
        _log_usage(route, model, resp, t0, True, user_id)
        calls = resp.function_calls or []
        if not calls:
            # Nudge once toward the final tool, then give up.
            if step < max_steps - 1:
                contents.append(resp.candidates[0].content)
                contents.append(types.Content(role="user", parts=[types.Part.from_text(
                    text=f"Call {final_tool} now with your result.")]))
                continue
            break
        contents.append(resp.candidates[0].content)
        replies = []
        for call in calls:
            args = dict(call.args or {})
            if call.name == final_tool:
                trace.append({"step": step, "tool": call.name})
                return AgentResult(final=args, trace=trace)
            result = run_tool(by_name, call.name, args)
            trace.append({"step": step, "tool": call.name, "args": args, "result_preview": str(result)[:200]})
            replies.append(types.Part.from_function_response(name=call.name, response={"result": result}))
        contents.append(types.Content(role="user", parts=replies))
    return AgentResult(final=None, trace=trace)


# ── Live API ephemeral tokens ────────────────────────────────────────────────


# The interviewer reports progress and ends the interview through function calls (handled in the browser).
LIVE_TOOLS = [{"function_declarations": [
    {"name": "question_started", "description": "Call immediately before asking planned main question number n.",
     "parameters": {"type": "OBJECT", "properties": {"n": {"type": "INTEGER", "description": "1-based question number"}}, "required": ["n"]}},
    {"name": "end_interview", "description": "Call once the last planned question AND its follow-ups have been answered "
     "(or the candidate asks to stop), right after thanking the candidate.", "parameters": {"type": "OBJECT", "properties": {}}},
]}]


def mint_live_token(*, system_prompt: str, voice: str | None = None) -> dict[str, Any]:
    """Single-use token locked to model + system prompt + transcription settings.
    The browser connects to the Live API with it; our real key never leaves the server."""
    s = get_settings()
    pool = get_pool("LIVE")
    now = datetime.now(UTC)
    last: BaseException | None = None
    for model in dict.fromkeys([s.gemini_model_live, s.gemini_model_live_fallback]):
        live_cfg: dict[str, Any] = {
            "tools": LIVE_TOOLS,
            "response_modalities": ["AUDIO"],
            "system_instruction": system_prompt,
            "input_audio_transcription": {},
            "output_audio_transcription": {},
            "session_resumption": {},
        }
        if voice:
            live_cfg["speech_config"] = {"voice_config": {"prebuilt_voice_config": {"voice_name": voice}}}
        try:
            key, key_id = pool.acquire()
        except NoHealthyKeyError as e:
            raise AIUnavailable(str(e)) from e
        try:
            tok = _client(key, "v1alpha").auth_tokens.create(
                config={
                    "uses": 1,
                    "expire_time": now + timedelta(minutes=30),
                    "new_session_expire_time": now + timedelta(minutes=1),
                    "live_connect_constraints": {"model": model, "config": live_cfg},
                    "http_options": {"api_version": "v1alpha"},
                }
            )
            return {"token": tok.name, "model": model, "expires_in_s": 1800, "start_within_s": 60}
        except Exception as e:  # noqa: BLE001
            pool.report(key_id, e)
            last = e
            log.warning("Live session setup failed for model %s (HTTP %s)", model, status_of(e))  # no secrets logged
    raise AIUnavailable("Could not mint a Live token") from last


# ── provider adapters (used by app.ai.llm) ───────────────────────────────────


class GeminiProvider(LLMProvider):
    name = "gemini"

    def available(self) -> bool:
        return bool(get_settings().keys_for("TEXT"))

    def generate_json(self, schema, call: Call):
        return generate_json(schema, call.prompt, system=call.system, route=call.route, user_id=call.user_id,
                             max_tokens=call.max_tokens, temperature=call.temperature, tier=call.tier)

    def generate_text(self, call: Call) -> str:
        return generate_text(call.prompt, system=call.system, route=call.route, user_id=call.user_id,
                             max_tokens=call.max_tokens, temperature=call.temperature, tier=call.tier)

    def stream_text(self, call: Call):
        yield from stream_text(call.prompt, system=call.system, route=call.route, user_id=call.user_id,
                               max_tokens=call.max_tokens, temperature=call.temperature, tier=call.tier)

    def run_agent(self, call: Call, tools: list[Tool], final_tool: str, max_steps: int) -> AgentResult:
        return run_agent(system=call.system or "", prompt=call.prompt, tools=tools, final_tool=final_tool,
                         route=call.route, user_id=call.user_id, max_steps=max_steps, tier=call.tier)


class GeminiEmbedder(Embedder):
    def __init__(self) -> None:
        self.dim = get_settings().gemini_embed_dim
        self.id = f"gemini-{self.dim}"

    def embed(self, texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        return embed(texts, task=task)
