"""Chaîne RAG simple (État actuel) : recherche -> génération -> citations, sans agent.

L'assistant complet (étapes 3 et 4) est maintidoc.agent.service.AgentService.
Cette chaîne reste utile comme référence de comparaison (« avant / après agent »).
"""
from __future__ import annotations

import time
from typing import Optional

from .config import Settings, get_settings
from .generation.answerer import Answerer
from .retrieval.retriever import Retriever
from .schemas import Answer


class MaintiDoc:
    def __init__(self, settings: Optional[Settings] = None, retriever: Optional[Retriever] = None,
                 answerer: Optional[Answerer] = None) -> None:
        self.settings = settings or get_settings()
        self.retriever = retriever or Retriever.load(self.settings)
        self.answerer = answerer or Answerer(self.settings)

    def ask(self, question: str, photo: Optional[bytes] = None, k: Optional[int] = None,
            user_groups: Optional[list[str]] = None) -> tuple[Answer, dict]:
        start = time.perf_counter()
        hits, debug = self.retriever.search(question, photo=photo, k=k, user_groups=user_groups)
        answer = self.answerer.answer(question, hits, photo=photo)
        answer.latency_s = round(time.perf_counter() - start, 3)
        from .retrieval.citations import validate_citations

        answer.citation_report = validate_citations(answer.answer, answer.hits)
        if self.retriever.mode == "offline":
            answer.warnings.append("Recherche en mode hors-ligne (TF-IDF) : installez les modèles pour BGE-M3 et CLIP.")
        return answer, debug
