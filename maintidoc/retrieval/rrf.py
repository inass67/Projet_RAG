"""Reciprocal Rank Fusion (RRF).

Problème : les scores de l'index texte (BGE-M3) et de l'index image (CLIP) ne sont
pas comparables (échelles différentes). RRF ne regarde que les RANGS :

    score_RRF(d) = Σ_listes  poids_liste / (k + rang_liste(d))

  - k (souvent 60) atténue l'écart entre le 1er et le 2e rang ;
  - un élément bien classé dans PLUSIEURS listes (ex. une figure trouvée à la fois
    par sa légende et par son image) remonte en tête.

Référence : Cormack, Clarke & Büttcher (2009), « Reciprocal Rank Fusion outperforms
Condorcet and individual rank learning methods », SIGIR.
"""
from __future__ import annotations

from typing import Mapping, Optional, Sequence


def reciprocal_rank_fusion(
    ranked_lists: Mapping[str, Sequence[str]],
    k: int = 60,
    weights: Optional[Mapping[str, float]] = None,
) -> list[tuple[str, float, dict[str, int]]]:
    """Fusionne plusieurs listes classées d'identifiants.

    Retourne [(id, score, {nom_liste: rang})] trié par score décroissant.
    Les rangs commencent à 1.
    """
    scores: dict[str, float] = {}
    ranks: dict[str, dict[str, int]] = {}
    for name, items in ranked_lists.items():
        w = (weights or {}).get(name, 1.0)
        for rank, item_id in enumerate(items, start=1):
            scores[item_id] = scores.get(item_id, 0.0) + w / (k + rank)
            ranks.setdefault(item_id, {})[name] = rank
    fused = sorted(scores.items(), key=lambda kv: (-kv[1], min(ranks[kv[0]].values())))
    return [(item_id, score, ranks[item_id]) for item_id, score in fused]
