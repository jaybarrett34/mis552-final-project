"""Vector helpers. Embeddings are packed float32 blobs; similarity is computed in Python over
the viewer's own rows (a few hundred at most). Swap this module for pgvector if corpora grow."""

from __future__ import annotations

import math
from array import array
from collections.abc import Sequence
from typing import Protocol


def pack(vec: Sequence[float]) -> tuple[bytes, float]:
    a = array("f", vec)
    return a.tobytes(), math.sqrt(sum(x * x for x in a)) or 1.0


def unpack(blob: bytes) -> array:
    a = array("f")
    a.frombytes(blob)
    return a


def cosine(q: Sequence[float], q_norm: float, blob: bytes, norm: float) -> float:
    v = unpack(blob)
    if len(v) != len(q):  # stored by a different embedder: not comparable
        return -1.0
    return sum(a * b for a, b in zip(q, v, strict=False)) / (q_norm * norm or 1.0)


class HasEmbedding(Protocol):
    embedding: bytes | None
    norm: float | None


def top_k(query_vec: Sequence[float], rows: Sequence[HasEmbedding], k: int = 4, min_score: float = 0.0):
    """[(score, row)] best first."""
    qn = math.sqrt(sum(x * x for x in query_vec)) or 1.0
    scored = [(cosine(query_vec, qn, r.embedding, r.norm or 1.0), r) for r in rows if r.embedding]
    scored.sort(key=lambda t: t[0], reverse=True)
    return [(s, r) for s, r in scored[:k] if s >= min_score]
