"""Cached demo mode. RecordingProvider wraps a live provider and appends every successful call to
backend/demo/recordings/<route>.jsonl; ReplayProvider serves those recordings with no key and no network.

Lookup: exact call key first (same route, system prompt, schema and prompt), else the most recent recording
for the same route and kind, so a slightly different demo input still shows a real recorded result."""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.ai.base import AgentResult, AIUnavailable, Call, LLMProvider, M, Tool, log_usage
from app.db import utcnow


class RecordingStore:
    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._by_key: dict[str, dict[str, Any]] = {}
        self._by_route: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        for f in sorted(self.root.glob("*.jsonl")) if self.root.is_dir() else []:
            for line in f.read_text().splitlines():
                if line.strip():
                    self._index(json.loads(line))
        self._loaded = True

    def _index(self, rec: dict[str, Any]) -> None:
        self._by_key[rec["key"]] = rec
        self._by_route[(rec["route"], rec["kind"])].append(rec)

    def find(self, call: Call) -> tuple[dict[str, Any] | None, bool]:
        """(record, exact)."""
        with self._lock:
            self._load()
            if call.key() in self._by_key:
                return self._by_key[call.key()], True
            same = self._by_route.get((call.route, call.kind))
            return (same[-1], False) if same else (None, False)

    def add(self, call: Call, output: Any) -> None:
        rec = {"key": call.key(), "kind": call.kind, "route": call.route, "schema": call.schema_name,
               "at": utcnow().isoformat(timespec="seconds"), "prompt_head": call.prompt[:160], "output": output}
        with self._lock:
            self._load()
            self.root.mkdir(parents=True, exist_ok=True)
            with (self.root / f"{call.route.replace('/', '_')}.jsonl").open("a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
            self._index(rec)

    def __len__(self) -> int:
        with self._lock:
            self._load()
            return len(self._by_key)


# Routes whose output only makes sense for the exact input: a nearest-match replay would answer a different
# question (help chat), label a different case (triage), shortlist for a different search (scout) or repeat a
# line from a different interview (interview turns ask the planned questions in order instead). These
# raise AIUnavailable instead, so the feature takes its honest non-AI fallback.
EXACT_ONLY = {"help.chat", "help.triage", "jobs.scout", "interview.turn"}


class ReplayProvider(LLMProvider):
    name = "replay"

    def __init__(self, store: RecordingStore):
        self.store = store

    def _get(self, call: Call) -> Any:
        t0 = time.perf_counter()
        rec, exact = self.store.find(call)
        if rec is not None and not exact and call.route in EXACT_ONLY:
            rec = None
        log_usage(provider=self.name, route=call.route, model="exact" if exact else "nearest", t0=t0,
                  ok=rec is not None, user_id=call.user_id)
        if rec is None:
            raise AIUnavailable(f"No recorded run for {call.route} (cached demo mode)")
        return rec["output"]

    def generate_json(self, schema: type[M], call: Call) -> M:
        return schema.model_validate(self._get(call))

    def generate_text(self, call: Call) -> str:
        return str(self._get(call))

    def run_agent(self, call: Call, tools: list[Tool], final_tool: str, max_steps: int) -> AgentResult:
        out = self._get(call)
        trace = [{**t, "replayed": True} for t in out.get("trace", [])][: max_steps * 4]
        return AgentResult(final=out.get("final"), trace=trace)


class RecordingProvider(LLMProvider):
    """Decorator: same behaviour as `inner`, plus a recording of every successful result."""

    def __init__(self, inner: LLMProvider, store: RecordingStore):
        self.inner, self.store = inner, store
        self.name = f"{inner.name}+rec"

    def available(self) -> bool:
        return self.inner.available()

    def generate_json(self, schema: type[M], call: Call) -> M:
        out = self.inner.generate_json(schema, call)
        self.store.add(call, out.model_dump(mode="json"))
        return out

    def generate_text(self, call: Call) -> str:
        out = self.inner.generate_text(call)
        self.store.add(call, out)
        return out

    def stream_text(self, call: Call):
        parts = []
        for chunk in self.inner.stream_text(call):
            parts.append(chunk)
            yield chunk
        self.store.add(call, "".join(parts))

    def run_agent(self, call: Call, tools: list[Tool], final_tool: str, max_steps: int) -> AgentResult:
        res = self.inner.run_agent(call, tools, final_tool, max_steps)
        if res.final is not None:
            self.store.add(call, {"final": res.final, "trace": res.trace})
        return res
