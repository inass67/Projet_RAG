"""Interface commune des bases vectorielles (Étape 1).

Toutes les bases exposent les mêmes opérations : le reste du code (recherche, agent)
ne sait pas si l'on utilise Qdrant, PGVector ou le stockage local.

Deux COLLECTIONS séparées (séparation index textuel / visuel) :
  - "text"  : passages, tableaux, lignes de tableaux, descriptions de figures (BGE-M3)
  - "image" : figures, encodées depuis l'image (CLIP)

Chaque point stocke le vecteur + TOUTE la provenance de l'élément (payload / colonnes) :
document_id, revision, page, element_type, label, section, access_groups,
equipment_type, source_file, content_hash, image_path...
"""
from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal, Optional

import numpy as np

from ..schemas import Element

Kind = Literal["text", "image"]
KINDS: tuple[Kind, ...] = ("text", "image")
NAMESPACE = uuid.UUID("6b1d8f8e-3c1f-4b8e-9a52-2f4f3e0c9d11")


def point_id(element_id: str) -> str:
    """Identifiant stable (UUID v5) : le même élément garde toujours le même point -> upsert."""
    return str(uuid.uuid5(NAMESPACE, element_id))


IMPORTED_TYPE = "IMPORTE"  # PDF importé par l'utilisateur : accepté quelle que soit la famille demandée


@dataclass
class SearchFilter:
    """Filtres appliqués DANS la base (avant le classement)."""
    access_groups: Optional[list[str]] = None   # l'élément doit partager au moins un groupe
    equipment_type: Optional[str] = None
    document_ids: Optional[list[str]] = None
    element_types: Optional[list[str]] = None
    roles: list[str] = field(default_factory=lambda: ["content", "index"])

    def accepts(self, e: Element) -> bool:
        if self.roles and e.role not in self.roles:
            return False
        if self.access_groups is not None and not set(self.access_groups) & set(e.access_groups):
            return False
        if self.equipment_type and e.equipment_type not in (self.equipment_type, IMPORTED_TYPE):
            return False
        if self.document_ids and e.document_id not in self.document_ids:
            return False
        if self.element_types and e.element_type not in self.element_types:
            return False
        return True


@dataclass
class CollectionInfo:
    kind: Kind
    embedder: str
    dim: int
    count: int


class VectorStore(ABC):
    backend: str = "abstract"

    def __init__(self, prefix: str = "maintidoc") -> None:
        self.prefix = prefix

    def collection(self, kind: Kind) -> str:
        return f"{self.prefix}_{kind}"

    # -- gestion des collections -------------------------------------------
    @abstractmethod
    def info(self, kind: Kind) -> Optional[CollectionInfo]:
        """None si la collection n'existe pas."""

    @abstractmethod
    def create(self, kind: Kind, dim: int, embedder: str) -> None:
        """(Re)crée la collection vide pour une dimension et un encodeur donnés."""

    def ensure(self, kind: Kind, dim: int, embedder: str) -> bool:
        """Crée la collection si besoin. Retourne True si elle a été (re)créée.

        Si l'encodeur ou la dimension change, les anciens vecteurs ne sont plus
        comparables : on recrée la collection (ré-indexation complète).
        """
        current = self.info(kind)
        if current is None or current.embedder != embedder or current.dim != dim:
            self.create(kind, dim, embedder)
            return True
        return False

    # -- données -----------------------------------------------------------
    @abstractmethod
    def upsert(self, kind: Kind, elements: list[Element], vectors: np.ndarray) -> None:
        """Insère ou met à jour (même element_id = même point)."""

    @abstractmethod
    def delete(self, kind: Kind, element_ids: list[str]) -> None: ...

    @abstractmethod
    def hashes(self, kind: Kind, document_id: str) -> dict[str, str]:
        """{element_id: content_hash} des éléments déjà stockés pour un document."""

    @abstractmethod
    def search(self, kind: Kind, vector: np.ndarray, k: int, flt: Optional[SearchFilter] = None
               ) -> list[tuple[Element, float]]: ...

    @abstractmethod
    def all_elements(self, kind: Kind, flt: Optional[SearchFilter] = None) -> list[Element]:
        """Tous les éléments (pour BM25 et l'évaluation)."""

    def get(self, kind: Kind, element_ids: list[str]) -> list[Element]:
        wanted = set(element_ids)
        return [e for e in self.all_elements(kind, SearchFilter(roles=[])) if e.element_id in wanted]

    def close(self) -> None:
        pass


def as_payload(e: Element) -> dict:
    """Payload stocké avec le vecteur : l'élément complet (provenance incluse)."""
    return e.model_dump()
