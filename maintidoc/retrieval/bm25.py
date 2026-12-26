"""BM25 : recherche lexicale (par mots exacts), complément de la recherche dense.

Pourquoi ? Les embeddings captent le SENS mais confondent souvent des codes courts proches
(AL-01 / AL-04, B03 / B01). BM25 récompense la présence EXACTE des mots et des codes rares.
La recherche « hybride » combine les deux par RRF.

score(d, q) = Σ_t  IDF(t) · tf(t,d)·(k1+1) / (tf(t,d) + k1·(1 - b + b·|d|/avgdl))
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Optional

from ..schemas import Element
from .text_utils import tokens


class BM25Index:
    def __init__(self, elements: list[Element], k1: float = 1.5, b: float = 0.75) -> None:
        self.elements = elements
        self.k1, self.b = k1, b
        self.docs = [Counter(tokens(e.text)) for e in elements]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avgdl = (sum(self.lengths) / len(self.lengths)) if self.lengths else 0.0
        df: Counter[str] = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q = tokens(query)
        out = []
        for d, length in zip(self.docs, self.lengths):
            s = 0.0
            for t in q:
                tf = d.get(t, 0)
                if tf:
                    denom = tf + self.k1 * (1 - self.b + self.b * length / (self.avgdl or 1))
                    s += self.idf.get(t, 0.0) * tf * (self.k1 + 1) / denom
            out.append(s)
        return out

    def search(self, query: str, k: int, accept=None) -> list[tuple[Element, float]]:
        scored = [(e, s) for e, s in zip(self.elements, self.scores(query)) if s > 0 and (accept is None or accept(e))]
        scored.sort(key=lambda x: -x[1])
        return scored[:k]

    def score_one(self, query: str, element_index: int) -> Optional[float]:
        return self.scores(query)[element_index] if 0 <= element_index < len(self.elements) else None
