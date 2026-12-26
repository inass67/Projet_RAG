"""Reranker multilingue (Étape 2) — base de l'adaptation de l'étape 6.

La recherche (dense + BM25 + image) ramène vite ~20 candidats, mais leur ORDRE est imparfait.
Un reranker « cross-encoder » lit la question ET le passage ensemble et produit un score de
pertinence bien plus précis (mais trop lent pour tout le corpus : on ne reclasse que les candidats).

  - Modèle : BAAI/bge-reranker-v2-m3 (multilingue, français inclus), via sentence-transformers.
  - Repli hors-ligne : reranker lexical transparent (codes exacts + recouvrement de mots).
Les figures sont reclassées via leur description (légende + OCR), comme demandé par le sujet.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from ..schemas import Element
from .text_utils import codes, content_words


class CrossEncoderReranker:
    def __init__(self, model_name: str = "BAAI/bge-reranker-v2-m3", device: Optional[str] = None,
                 max_length: int = 512) -> None:
        from sentence_transformers import CrossEncoder

        self.name = model_name
        self.model = CrossEncoder(model_name, device=device, max_length=max_length)

    def score(self, query: str, elements: Sequence[Element], prior: Optional[Sequence[float]] = None) -> list[float]:
        if not elements:
            return []
        # le modèle n'a pas besoin de l'a priori : il lit la question et le passage ensemble
        raw = self.model.predict([(query, e.text) for e in elements], show_progress_bar=False)
        scores = [float(x) for x in raw]
        if any(s < 0 or s > 1 for s in scores):  # logits -> probabilités
            scores = [1 / (1 + math.exp(-s)) for s in scores]
        return scores


class LexicalReranker:
    """Repli sans modèle : score dans [0, 1] explicable, combinaison de 3 signaux.

    - lexical : codes de la question (AL-04, B03...) retrouvés (0,55) + mots porteurs de sens (0,45)
    - identifiant exact : bonus +0,15 si l'élément EST le code demandé (label = AL-01 pour « sens de AL-01 »)
    - a priori : ordre de la fusion RRF (0,4), pour ne pas jeter l'information sémantique
    """

    name = "offline-lexical-reranker"

    def score(self, query: str, elements: Sequence[Element], prior: Optional[Sequence[float]] = None) -> list[float]:
        q_codes = codes(query)
        q_words = content_words(query)
        if prior is None:
            prior = [1.0 - i / max(len(elements), 1) for i in range(len(elements))]
        p_max = max(prior) if prior else 1.0
        out = []
        for e, p in zip(elements, prior):
            text = f"{e.label or ''} {e.text}"
            word_score = len(q_words & content_words(text)) / len(q_words) if q_words else 0.0
            lexical = (0.55 * len(q_codes & codes(text)) / len(q_codes) + 0.45 * word_score) if q_codes else word_score
            exact = 0.15 if e.label and e.label.upper() in q_codes else 0.0
            out.append(min(1.0, 0.6 * lexical + 0.4 * (p / p_max if p_max else 0.0) + exact))
        return out


class NoReranker:
    name = "none"

    def score(self, query: str, elements: Sequence[Element], prior: Optional[Sequence[float]] = None) -> list[float]:
        n = len(elements)
        return [1.0 - i / max(n, 1) for i in range(n)]  # conserve l'ordre de la fusion


def create_reranker(settings, mode: Optional[str] = None):
    mode = mode or settings.reranker_mode
    if mode == "adapted":  # Étape 6 : reranker issu du fine-tuning ciblé
        from .learned_reranker import AdaptedCrossEncoder, LearnedFeatureReranker

        d = settings.adapted_reranker_dir
        if (d / "config.json").exists():
            return AdaptedCrossEncoder(d), []
        if (d / "feature_reranker.pkl").exists():
            return LearnedFeatureReranker.load(d / "feature_reranker.pkl"), []
        return LexicalReranker(), [f"Reranker adapté absent ({d}) : lancez scripts/finetune_reranker.py"]
    if mode == "none":
        return NoReranker(), []
    if mode == "lexical":
        return LexicalReranker(), []
    try:
        if settings.embedding_mode == "offline" and mode == "auto":
            raise ImportError("mode hors-ligne")
        return CrossEncoderReranker(settings.reranker_model), []
    except Exception as exc:
        if mode == "model":
            raise
        return LexicalReranker(), [f"Reranker {settings.reranker_model} indisponible ({exc.__class__.__name__}) : "
                                   f"repli sur le reranker lexical."]
