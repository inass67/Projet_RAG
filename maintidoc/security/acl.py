"""Contrôle d'accès documentaire (Étape 5) — sujet §4.2 et §9.

Politique : config/document_acl.yaml (document -> groupes, famille d'équipement, classification, fiabilité).
  1. INGESTION   : apply_policy() inscrit les groupes et la provenance dans CHAQUE élément indexé ;
  2. RECHERCHE   : SearchFilter(access_groups=...) filtre DANS la base, AVANT le classement (rien ne fuit
                   par les scores) ;
  3. APRÈS       : filter_hits() re-vérifie chaque résultat (défense en profondeur, si un filtre de base échoue) ;
  4. AFFICHAGE   : can_view() est appelé à l'ouverture d'une page / figure par l'API.
Principe du moindre privilège : un document absent de la politique n'est visible que du groupe admin.
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

import yaml

from ..schemas import DocumentInfo, Element


@lru_cache(maxsize=8)
def _load(path: str, mtime: float) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}


def load_policy(path: Path) -> dict:
    path = Path(path)
    if not path.exists():
        return {"default": {"access_groups": ["maintenance"]}, "documents": {}}
    return _load(str(path), path.stat().st_mtime)


def effective_policy(settings) -> dict:
    """config/document_acl.yaml + documents importés depuis l'interface (chacun réservé à son auteur).
    Un document officiel garde toujours sa propre politique : les identifiants « IMP-… » ne peuvent pas la remplacer."""
    from ..ingestion.uploads import upload_policies

    base = load_policy(settings.acl_file)
    official = base.get("documents") or {}
    imported = {k: v for k, v in upload_policies(settings).items() if k not in official}
    return {**base, "documents": {**official, **imported}}


def policy_for(policy: dict, document_id: str) -> dict:
    default = policy.get("default") or {}
    return {**default, **((policy.get("documents") or {}).get(document_id) or {})}


def policy_signature(policy: dict, document_id: str) -> str:
    """Empreinte de la politique d'un document : si elle change, l'indexation met les éléments à jour."""
    return hashlib.sha256(json.dumps(policy_for(policy, document_id), sort_keys=True).encode()).hexdigest()[:16]


def apply_policy(info: DocumentInfo, elements: list[Element], policy: dict) -> list[str]:
    p = policy_for(policy, info.document_id)
    for e in elements:
        e.access_groups = sorted(p.get("access_groups") or ["admin"])
        e.equipment_type = p.get("equipment_type", e.equipment_type)
        e.equipment_family = p.get("equipment_family")
        e.classification = p.get("classification")
        e.trusted = bool(p.get("trusted", False))
        e.content_hash = e.compute_hash()
    warnings = []
    if info.document_id not in (policy.get("documents") or {}):
        warnings.append(f"{info.document_id} absent de document_acl.yaml : accès restreint au groupe admin.")
    return warnings


def can_view(user: Optional[dict], element: Element) -> bool:
    return bool(user) and bool(set(user.get("groups", [])) & set(element.access_groups))


def filter_hits(hits: Iterable, user_groups: Optional[list[str]]):
    """Défense en profondeur : retire tout résultat que l'utilisateur n'a pas le droit de voir."""
    if user_groups is None:
        return list(hits), 0
    kept, dropped = [], 0
    for h in hits:
        if set(user_groups) & set(h.element.access_groups):
            kept.append(h)
        else:
            dropped += 1
    return kept, dropped
