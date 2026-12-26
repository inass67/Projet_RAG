"""Base vectorielle Qdrant (choix du sujet).

Deux modes, même code :
  - QDRANT_URL vide  -> mode « embarqué » : Qdrant stocke tout dans data/qdrant/ (aucun serveur,
    idéal pour un PC portable) ;
  - QDRANT_URL=http://localhost:6333 -> serveur Qdrant (docker compose up qdrant).

Chaque élément = un point : id UUID stable, vecteur, payload = élément complet (provenance).
Des index de payload accélèrent les filtres (document_id, access_groups, role...).
"""
from __future__ import annotations

import atexit
from pathlib import Path
from typing import Optional

import numpy as np

from ..schemas import Element
from .base import CollectionInfo, Kind, SearchFilter, VectorStore, as_payload, point_id

_CLIENTS: dict[str, object] = {}  # le mode embarqué n'accepte qu'un client par dossier


def _close_all() -> None:
    """Ferme proprement les clients à la sortie (évite le message « Exception ignored in __del__ »)."""
    for client in list(_CLIENTS.values()):
        try:
            client.close()
        except Exception:
            pass
    _CLIENTS.clear()


atexit.register(_close_all)


def _client(url: str, path: Path):
    from qdrant_client import QdrantClient

    key = url or str(Path(path).resolve())
    if key not in _CLIENTS:
        if url:
            _CLIENTS[key] = QdrantClient(url=url, timeout=30)
        else:
            Path(path).mkdir(parents=True, exist_ok=True)
            _CLIENTS[key] = QdrantClient(path=str(path))
    return _CLIENTS[key]


class QdrantStore(VectorStore):
    backend = "qdrant"
    INDEXED_FIELDS = ("document_id", "element_type", "access_groups", "role", "equipment_type", "label")

    def __init__(self, url: str = "", path: Path = Path("data/qdrant"), prefix: str = "maintidoc") -> None:
        super().__init__(prefix)
        from qdrant_client import models

        self.models = models
        self.client = _client(url, path)
        self.mode = "serveur" if url else "embarqué"
        self.meta_collection = f"{prefix}_meta"
        if not self.client.collection_exists(self.meta_collection):
            self.client.create_collection(
                self.meta_collection, vectors_config=models.VectorParams(size=1, distance=models.Distance.DOT))

    # ------------------------------------------------------------------ #
    def _filter(self, flt: Optional[SearchFilter], document_id: Optional[str] = None):
        m = self.models
        must = []
        if flt is not None:
            if flt.roles:
                must.append(m.FieldCondition(key="role", match=m.MatchAny(any=list(flt.roles))))
            if flt.access_groups is not None:
                must.append(m.FieldCondition(key="access_groups", match=m.MatchAny(any=list(flt.access_groups) or ["__aucun__"])))
            if flt.equipment_type:
                must.append(m.FieldCondition(key="equipment_type", match=m.MatchAny(any=[flt.equipment_type, "IMPORTE"])))
            if flt.document_ids:
                must.append(m.FieldCondition(key="document_id", match=m.MatchAny(any=list(flt.document_ids))))
            if flt.element_types:
                must.append(m.FieldCondition(key="element_type", match=m.MatchAny(any=list(flt.element_types))))
        if document_id:
            must.append(m.FieldCondition(key="document_id", match=m.MatchValue(value=document_id)))
        return m.Filter(must=must) if must else None

    def info(self, kind: Kind) -> Optional[CollectionInfo]:
        name = self.collection(kind)
        if not self.client.collection_exists(name):
            return None
        meta = self.client.retrieve(self.meta_collection, ids=[point_id(name)], with_payload=True)
        if not meta:
            return None
        count = self.client.count(name, exact=True).count
        return CollectionInfo(kind, meta[0].payload["embedder"], int(meta[0].payload["dim"]), count)

    def create(self, kind: Kind, dim: int, embedder: str) -> None:
        m = self.models
        name = self.collection(kind)
        if self.client.collection_exists(name):
            self.client.delete_collection(name)
        self.client.create_collection(name, vectors_config=m.VectorParams(size=dim, distance=m.Distance.COSINE))
        # Certaines versions du mode embarqué conservent des points après delete_collection + create_collection :
        # on vérifie que la collection recréée est VIDE, et on la purge sinon.
        if self.client.count(name, exact=True).count:
            self.client.delete(name, points_selector=m.FilterSelector(filter=m.Filter(must=[])))
        for fld in self.INDEXED_FIELDS:
            try:  # ignoré (avec un avertissement) en mode embarqué
                self.client.create_payload_index(name, field_name=fld, field_schema=m.PayloadSchemaType.KEYWORD)
            except Exception:
                pass
        self.client.upsert(self.meta_collection, points=[m.PointStruct(
            id=point_id(name), vector=[1.0], payload={"embedder": embedder, "dim": dim, "kind": kind})])

    def upsert(self, kind: Kind, elements: list[Element], vectors: np.ndarray) -> None:
        if not elements:
            return
        m = self.models
        points = [m.PointStruct(id=point_id(e.element_id), vector=np.asarray(v, float).tolist(), payload=as_payload(e))
                  for e, v in zip(elements, vectors)]
        for i in range(0, len(points), 128):
            self.client.upsert(self.collection(kind), points=points[i:i + 128], wait=True)

    def delete(self, kind: Kind, element_ids: list[str]) -> None:
        if element_ids:
            self.client.delete(self.collection(kind),
                               points_selector=self.models.PointIdsList(points=[point_id(i) for i in element_ids]))

    def _scroll(self, kind: Kind, flt=None, payload=True):
        name = self.collection(kind)
        if not self.client.collection_exists(name):
            return
        offset = None
        while True:
            points, offset = self.client.scroll(name, scroll_filter=flt, limit=256, offset=offset,
                                                with_payload=payload, with_vectors=False)
            yield from points
            if offset is None:
                break

    def hashes(self, kind: Kind, document_id: str) -> dict[str, str]:
        return {p.payload["element_id"]: p.payload.get("content_hash", "")
                for p in self._scroll(kind, self._filter(None, document_id), payload=True)}

    def search(self, kind: Kind, vector: np.ndarray, k: int, flt: Optional[SearchFilter] = None
               ) -> list[tuple[Element, float]]:
        name = self.collection(kind)
        q = np.asarray(vector, float).reshape(-1)
        if not self.client.collection_exists(name) or not np.any(q):
            return []
        res = self.client.query_points(name, query=q.tolist(), limit=k, query_filter=self._filter(flt),
                                       with_payload=True)
        return [(Element(**p.payload), float(p.score)) for p in res.points if p.score > 0]

    def all_elements(self, kind: Kind, flt: Optional[SearchFilter] = None) -> list[Element]:
        return [Element(**p.payload) for p in self._scroll(kind, self._filter(flt))]
