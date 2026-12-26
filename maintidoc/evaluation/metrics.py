"""Métriques d'évaluation (Étape 6) — sujet §10 « Indicateurs ».

Recherche   : Recall@k, nDCG@k, MRR@k (pertinence binaire, sensible au DOCUMENT : « FIG-01 » du manuel SAN
              n'est pas « FIG-01 » d'un autre document).
Réponses    : exactitude (faits attendus présents), complétude (part des faits), fidélité (taux de soutien des
              citations), abstention justifiée / réponse non fondée.
Citations   : validité (étiquette réellement fournie) et soutien réel de l'affirmation.
Performance : latence médiane et p95.

Format d'une référence attendue : "AL-01" (document par défaut SAN-MAN-001), "SWF-MAN-002:TMP-01",
"Section 4" ou "SAN-MAN-001:Section 4".
"""
from __future__ import annotations

import math
import re
from statistics import median
from typing import Iterable, Sequence

from ..retrieval.text_utils import normalize
from ..schemas import Element

DEFAULT_DOC = "SAN-MAN-001"
SECTION_EXPECT_RE = re.compile(r"^Section\s+(\d+)$", re.IGNORECASE)


def split_ref(expected: str) -> tuple[str, str]:
    expected = expected.strip()
    if ":" in expected:
        doc, ref = expected.split(":", 1)
        return doc.strip(), ref.strip()
    return DEFAULT_DOC, expected


def defines(e: Element) -> set[str]:
    """Références qu'un élément CONTIENT réellement (pas un simple renvoi de l'annexe d'index)."""
    if e.role == "index":
        return set()
    refs = {e.label} if e.label else set()
    if e.element_type == "table_row" and e.ref_ids:
        refs.add(e.ref_ids[0])  # une ligne appartient à son tableau (ex. ALARM-TAB-01)
    return refs


def is_relevant(e: Element, expected: str) -> bool:
    doc, ref = split_ref(expected)
    if e.document_id != doc:
        return False
    m = SECTION_EXPECT_RE.match(ref)
    if m:
        return e.section_number == m.group(1)
    return ref in defines(e)


def recall_at_k(ranked: Sequence[Element], expected: Sequence[str], k: int) -> float:
    if not expected:
        return 0.0
    top = ranked[:k]
    return sum(any(is_relevant(e, x) for e in top) for x in expected) / len(expected)


def mrr_at_k(ranked: Sequence[Element], expected: Sequence[str], k: int) -> float:
    for rank, e in enumerate(ranked[:k], start=1):
        if any(is_relevant(e, x) for x in expected):
            return 1.0 / rank
    return 0.0


def ndcg_at_k(ranked: Sequence[Element], expected: Sequence[str], k: int, corpus: Sequence[Element]) -> float:
    gains = [1.0 if any(is_relevant(e, x) for x in expected) else 0.0 for e in ranked[:k]]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains))
    n_relevant = sum(any(is_relevant(e, x) for x in expected) for e in corpus)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(k, n_relevant)))
    return dcg / ideal if ideal else 0.0


# --------------------------------------------------------------------------- #
# Réponses
# --------------------------------------------------------------------------- #
def fact_present(answer: str, fact: str) -> bool:
    """Un « fait » est une liste d'alternatives séparées par | : « degrade|dégradé »."""
    a = normalize(answer)
    return any(normalize(alt) in a for alt in fact.split("|"))


def exactness(answer: str, facts: Sequence[str]) -> float:
    """1 si TOUS les faits attendus sont présents (exactitude stricte), sinon 0."""
    return float(all(fact_present(answer, f) for f in facts)) if facts else 1.0


def completeness(answer: str, facts: Sequence[str]) -> float:
    return sum(fact_present(answer, f) for f in facts) / len(facts) if facts else 1.0


def forbidden_absent(answer: str, forbidden: Sequence[str]) -> bool:
    return not any(fact_present(answer, f) for f in forbidden)


def percentile(values: Iterable[float], p: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    idx = min(len(v) - 1, max(0, math.ceil(p / 100 * len(v)) - 1))
    return v[idx]


def latency_summary(values: Sequence[float]) -> dict:
    return {"p50_s": round(median(values), 3) if values else 0.0, "p95_s": round(percentile(values, 95), 3),
            "max_s": round(max(values), 3) if values else 0.0, "n": len(values)}
