"""Local, deterministic embeddings (no key, no network): signed feature hashing of word unigrams, word bigrams
and character trigrams, log-scaled and L2-normalized. Weaker than a neural model on synonyms, but it is stable
across runs, which is what cached demo mode and the Claude path (Claude has no embedding endpoint) need."""

from __future__ import annotations

import hashlib
import math
import re

from app.ai.base import Embedder

_WORD = re.compile(r"[a-z0-9+#.]+")
STOP = frozenset("a an and are as at be by for from has have in is it of on or the to with will you your our we "
                 "experience experienced using use used".split())


def _features(text: str) -> list[tuple[str, float]]:
    words = [w.strip(".") for w in _WORD.findall(text.lower())]
    words = [w for w in words if w and w not in STOP]
    feats: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in words]
    feats += [(f"b:{a}_{b}", 0.7) for a, b in zip(words, words[1:], strict=False)]
    for w in words:
        padded = f"^{w}$"
        feats += [(f"c:{padded[i:i + 3]}", 0.25) for i in range(len(padded) - 2)]
    return feats


class HashingEmbedder(Embedder):
    min_score = 0.1  # hashing cosines run lower than neural ones (0.15-0.3 for a real match)

    def __init__(self, dim: int = 512):
        self.dim = dim
        self.id = f"local-hash-{dim}"

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for feat, w in _features(text):
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")
            v[h % self.dim] += w if (h >> 63) & 1 else -w
        v = [math.copysign(math.log1p(abs(x)), x) for x in v]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed(self, texts: list[str], task: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
        return [self._vec(t[:8000]) for t in texts]
