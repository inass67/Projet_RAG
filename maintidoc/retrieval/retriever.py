"""Recherche hybride multimodale (Étapes 1 et 2).

Question (+ photo)  ──►  4 listes classées, filtrées par droits d'accès DANS la base :
   dense       : question -> collection texte (BGE-M3)
   bm25        : question -> mots/codes exacts (BM25)
   image_text  : question -> collection image (CLIP texte multilingue)
   image_photo : photo    -> collection image (CLIP image)
        │  fusion RRF pondérée
        ▼
   20 candidats ──► reranker multilingue ──► sélection des preuves ──► top-k sourcé

Chaque brique peut être désactivée (RetrievalConfig) pour mesurer son apport (étape 6).
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from functools import partial
from typing import Optional

from ..config import Settings, get_settings
from ..indexing.embedders import BGEM3TextEmbedder, ClipImageEmbedder, OfflineImageEmbedder
from ..indexing.sync import load_tfidf
from ..ingestion.ocr import ocr_png
from ..schemas import Element, SearchHit
from ..stores import SearchFilter, VectorStore, create_store
from ..security.acl import filter_hits
from .bm25 import BM25Index
from .evidence import select_evidence
from .reranker import create_reranker
from .rrf import reciprocal_rank_fusion
from .text_utils import codes


@dataclass
class RetrievalConfig:
    dense: bool = True
    bm25: bool = True
    image: bool = True
    rerank: bool = True
    evidence: bool = True

    @classmethod
    def baseline(cls) -> "RetrievalConfig":
        """Configuration équivalente à l'« État actuel » (dense + image, RRF, sans reranker)."""
        return cls(dense=True, bm25=False, image=True, rerank=False, evidence=False)


class HybridRetriever:
    def __init__(self, settings: Settings, store: VectorStore, text_embedder, image_embedder, reranker,
                 warnings: Optional[list[str]] = None, ocr=None) -> None:
        self.settings = settings
        self.store = store
        self.text_embedder = text_embedder
        self.image_embedder = image_embedder
        self.reranker = reranker
        self.warnings = warnings or []
        self.ocr = ocr or partial(ocr_png, lang=settings.ocr_lang)
        self.refresh_lexical()

    # ------------------------------------------------------------------ #
    @classmethod
    def load(cls, settings: Optional[Settings] = None, backend: Optional[str] = None,
             reranker_mode: Optional[str] = None, store: Optional[VectorStore] = None) -> "HybridRetriever":
        settings = settings or get_settings()
        store = store or create_store(settings, backend)
        text_info, image_info = store.info("text"), store.info("image")
        if text_info is None or text_info.count == 0:
            raise RuntimeError("Base vectorielle vide : lancez d'abord  python scripts/index.py")
        if text_info.embedder.startswith("offline"):
            text_emb = load_tfidf(settings)
            image_emb = OfflineImageEmbedder(text_emb)
        else:
            text_emb = BGEM3TextEmbedder(settings.text_model)
            image_emb = ClipImageEmbedder(settings.clip_image_model, settings.clip_text_model)
        if settings.embedding_mode == "offline" and (reranker_mode or settings.reranker_mode) == "auto":
            reranker_mode = "lexical"
        reranker, warns = create_reranker(settings, reranker_mode)
        if image_info is None:
            warns.append("Collection image absente : recherche visuelle désactivée.")
        return cls(settings, store, text_emb, image_emb, reranker, warns)

    def reload_after_sync(self) -> None:
        """Après une indexation (ex. PDF importé) : le TF-IDF hors ligne est réappris sur tout le corpus,
        l'encodeur de requêtes doit donc être rechargé, puis l'index BM25 reconstruit."""
        if self.text_embedder.name.startswith("offline"):
            self.text_embedder = load_tfidf(self.settings)
            self.image_embedder = OfflineImageEmbedder(self.text_embedder)
        self.refresh_lexical()

    def refresh_lexical(self) -> None:
        """(Re)construit l'index BM25 à partir des éléments présents dans la base."""
        self.corpus = self.store.all_elements("text", SearchFilter(roles=["content", "index"]))
        self.bm25 = BM25Index(self.corpus)

    @property
    def mode(self) -> str:
        return "offline" if self.text_embedder.name.startswith("offline") else "models"

    def describe(self) -> dict:
        t, i = self.store.info("text"), self.store.info("image")
        return {
            "backend": self.store.backend,
            "mode": self.mode,
            "text_embedder": self.text_embedder.name,
            "image_embedder": self.image_embedder.name,
            "reranker": self.reranker.name,
            "text_count": t.count if t else 0,
            "image_count": i.count if i else 0,
        }

    # ------------------------------------------------------------------ #
    def search(self, query: str, photo: Optional[bytes] = None, k: Optional[int] = None,
               user_groups: Optional[list[str]] = None, equipment_type: Optional[str] = None,
               config: Optional[RetrievalConfig] = None, photo_ocr: Optional[str] = None,
               visual_query: Optional[str] = None) -> tuple[list[SearchHit], dict]:
        s, cfg = self.settings, config or RetrievalConfig()
        k = k or s.top_k_final
        t0 = time.perf_counter()
        flt = SearchFilter(access_groups=user_groups, equipment_type=equipment_type)
        debug: dict = {"mode": self.mode, "reranker": self.reranker.name if cfg.rerank else "aucun"}

        if photo and photo_ocr is None:
            photo_ocr = self.ocr(photo)
        if photo_ocr:
            debug["photo_ocr"] = photo_ocr
        full_query = f"{query} {photo_ocr or ''}".strip()

        lists: dict[str, list[str]] = {}
        pool: dict[str, Element] = {}

        def add(name: str, results: list[tuple[Element, float]]) -> None:
            lists[name] = [e.element_id for e, _ in results]
            for e, _ in results:
                pool.setdefault(e.element_id, e)

        if cfg.dense:
            add("dense", self.store.search("text", self.text_embedder.encode([full_query])[0], s.top_k_text, flt))
        if cfg.bm25:
            add("bm25", self.bm25.search(full_query, s.top_k_bm25, accept=flt.accepts))
        if cfg.image:
            img_flt = SearchFilter(access_groups=user_groups, equipment_type=equipment_type)
            res = self.store.search("image", self.image_embedder.encode_text_queries([full_query])[0], s.top_k_image, img_flt)
            add("image_text", _relative_cut(res, s.image_min_relative_score))
            if visual_query:  # mots-clés visuels saisis par le technicien (ex. « orange LED front panel »)
                res = self.store.search("image", self.image_embedder.encode_text_queries([visual_query])[0],
                                        s.top_k_image, img_flt)
                add("image_keywords", _relative_cut(res, s.image_min_relative_score))
            if photo:
                res = self.store.search("image", self.image_embedder.encode_photo_query(photo, photo_ocr or "")[0],
                                        s.top_k_image, img_flt)
                add("image_photo", _relative_cut(res, s.image_min_relative_score))
                # Famille d'équipement déduite de la figure la plus proche de la photo (indice, pas diagnostic) :
                # évite de répondre avec les voyants d'un AUTRE équipement (orange du switch ≠ orange de la baie).
                if res and not equipment_type:
                    equipment_type = res[0][0].equipment_type
                    debug["equipment_type_from_photo"] = equipment_type
        debug["lists"] = lists

        weights = {"dense": s.weight_dense, "bm25": s.weight_bm25, "image_text": s.weight_image, "image_photo": s.weight_image,
                   "image_keywords": s.weight_image}
        fused = reciprocal_rank_fusion(lists, k=s.rrf_k, weights=weights)
        if equipment_type:
            fused = [f for f in fused if pool[f[0]].equipment_type in (equipment_type, "IMPORTE")]
        n_candidates = s.rerank_candidates if (cfg.rerank or cfg.evidence) else k
        candidates = [SearchHit(element=pool[i], score=score, rank=r, sources=ranks)
                      for r, (i, score, ranks) in enumerate(fused[:n_candidates], start=1)]

        # Étape 5 — défense en profondeur : re-contrôle des droits APRÈS la base, et quarantaine des
        # passages suspects d'injection (ils ne sont jamais transmis au modèle ni cités).
        candidates, dropped = filter_hits(candidates, user_groups)
        if dropped:
            debug["acl_dropped"] = dropped
        quarantined = [h for h in candidates if h.element.security_flags]
        if quarantined:
            debug["quarantined"] = [f"{h.element.document_id}:{h.element.label or h.element.element_id}"
                                    for h in quarantined]
            candidates = [h for h in candidates if not h.element.security_flags]

        if cfg.rerank and candidates:
            # Le reranker juge la pertinence par rapport à la QUESTION ; de la photo on ne garde que les
            # codes lus (ex. AL-01), pas tout le texte OCR qui noierait la question.
            rerank_query = " ".join([query, *sorted(codes(photo_ocr or ""))]).strip()
            debug["rerank_query"] = rerank_query
            scores = self.reranker.score(rerank_query, [h.element for h in candidates], prior=[h.score for h in candidates])
            for h, sc in zip(candidates, scores):
                h.rerank_score = round(float(sc), 4)
            candidates.sort(key=lambda h: -(h.rerank_score or 0))

        if cfg.evidence and not cfg.rerank and candidates:
            # sans reranker, les scores RRF (~0,03) ne sont pas sur l'échelle [0, 1] attendue par la sélection
            top = candidates[0].score or 1.0
            for h in candidates:
                h.rerank_score = h.score / top
        if cfg.evidence:
            hits, notes = select_evidence(candidates, k, s.evidence_min_relative, s.index_role_penalty,
                                          specific=any(not c.startswith("FIG-") for c in codes(full_query)),
                                          want_figure=bool(photo))
            debug["evidence_notes"] = notes
        else:
            hits = candidates[:k]
            for r, h in enumerate(hits, start=1):
                h.rank = r
        debug["latency_s"] = round(time.perf_counter() - t0, 3)
        return hits, debug


def _relative_cut(results: list[tuple[Element, float]], ratio: float) -> list[tuple[Element, float]]:
    """L'index image est petit : sans seuil, il renverrait toutes les figures, même hors sujet."""
    if not results:
        return results
    best = results[0][1]
    return [(e, sc) for e, sc in results if sc >= best * ratio]


# Compatibilité : l'ancien nom reste utilisable.
Retriever = HybridRetriever
