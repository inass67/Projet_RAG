"""Adaptateurs du retriever MaintiDoc vers les frameworks du schéma d'architecture.

- LangChain  : MaintiDocLangChainRetriever (BaseRetriever) -> utilisable dans toute chaîne LangChain
               et dans l'agent LangGraph (étape 3).
- LlamaIndex : MaintiDocLlamaIndexRetriever (BaseRetriever) -> « RAG documentaire LlamaIndex + BGE-M3 »
               de la figure 1 : un QueryEngine LlamaIndex peut s'appuyer sur NOTRE recherche hybride
               (mêmes droits d'accès, même reranker, mêmes citations).
Chaque document / nœud transporte la provenance complète dans ses métadonnées.
"""
from __future__ import annotations

from typing import Any, Optional


def element_metadata(hit) -> dict:
    e = hit.element
    return {
        "element_id": e.element_id, "document_id": e.document_id, "revision": e.revision, "page": e.page,
        "element_type": e.element_type, "label": e.label, "section": e.section,
        "image_path": e.image_path, "score": hit.rerank_score if hit.rerank_score is not None else hit.score,
        "citation": e.citation(),
    }


def make_langchain_retriever(retriever, user_groups: Optional[list[str]] = None, k: int = 5):
    from langchain_core.callbacks import CallbackManagerForRetrieverRun
    from langchain_core.documents import Document
    from langchain_core.retrievers import BaseRetriever

    class MaintiDocLangChainRetriever(BaseRetriever):
        """Recherche hybride MaintiDoc exposée comme un retriever LangChain."""

        engine: Any
        groups: Optional[list[str]] = None
        top_k: int = 5

        def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun):
            hits, _ = self.engine.search(query, k=self.top_k, user_groups=self.groups)
            return [Document(page_content=h.element.text, metadata=element_metadata(h)) for h in hits]

    return MaintiDocLangChainRetriever(engine=retriever, groups=user_groups, top_k=k)


def make_llamaindex_retriever(retriever, user_groups: Optional[list[str]] = None, k: int = 5):
    from llama_index.core.retrievers import BaseRetriever
    from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode

    class MaintiDocLlamaIndexRetriever(BaseRetriever):
        def __init__(self) -> None:
            super().__init__()
            self._engine, self._groups, self._k = retriever, user_groups, k

        def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
            hits, _ = self._engine.search(query_bundle.query_str, k=self._k, user_groups=self._groups)
            return [NodeWithScore(node=TextNode(id_=h.element.element_id, text=h.element.text,
                                                metadata=element_metadata(h)),
                                  score=element_metadata(h)["score"]) for h in hits]

    return MaintiDocLlamaIndexRetriever()
