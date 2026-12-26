"""Fabrique des bases vectorielles."""
from __future__ import annotations

import warnings as _warnings

from ..config import Settings
from .base import KINDS, CollectionInfo, Kind, SearchFilter, VectorStore, point_id
from .local_store import LocalStore


def create_store(settings: Settings, backend: str | None = None) -> VectorStore:
    backend = (backend or settings.vector_backend).lower()
    if backend == "pgvector":
        try:
            from .pgvector_store import PgVectorStore
        except ImportError as exc:
            raise RuntimeError("pgvector choisi mais psycopg/pgvector non installés : pip install -r requirements.txt") from exc
        try:
            return PgVectorStore(settings.pg_dsn, settings.collection_prefix)
        except Exception as exc:
            raise RuntimeError(
                f"Connexion PostgreSQL impossible ({exc.__class__.__name__}). "
                "Lancez : docker compose up -d postgres   ou choisissez MAINTIDOC_VECTOR_BACKEND=qdrant") from exc
    if backend == "qdrant":
        try:
            from .qdrant_store import QdrantStore

            return QdrantStore(settings.qdrant_url, settings.qdrant_path, settings.collection_prefix)
        except ImportError:
            _warnings.warn("qdrant-client absent : repli sur le stockage local (pip install qdrant-client)")
            return LocalStore(settings.store_dir / "local", settings.collection_prefix)
    if backend == "local":
        return LocalStore(settings.store_dir / "local", settings.collection_prefix)
    raise ValueError(f"Base vectorielle inconnue : {backend} (qdrant | pgvector | local)")


__all__ = ["KINDS", "CollectionInfo", "Kind", "SearchFilter", "VectorStore", "create_store", "point_id"]
