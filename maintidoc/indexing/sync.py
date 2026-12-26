"""Synchronisation du corpus vers la base vectorielle (Étape 1 : persistance et mise à jour).

Pour chaque PDF de data/raw :
  1. empreinte SHA-256 du fichier -> inchangé depuis la dernière indexation ? on passe ;
  2. sinon extraction (PyMuPDF) -> éléments avec content_hash ;
  3. comparaison avec la base : éléments NOUVEAUX ou MODIFIÉS -> encodés puis upsert ;
     éléments DISPARUS (ex. paragraphe supprimé dans la révision suivante) -> supprimés ;
     éléments identiques -> rien (pas de ré-encodage, gain de temps GPU) ;
  4. registre mis à jour (révision, empreinte, encodeurs, date) + journal des exécutions.
Un changement d'encodeur ou de dimension recrée la collection (vecteurs non comparables).
"""
from __future__ import annotations

import json
import pickle
from pathlib import Path
from typing import Optional

import numpy as np

from ..config import Settings, get_settings
from ..indexing.embedders import TfidfTextEmbedder, create_embedders
from ..ingestion.pipeline import file_sha256, ingest_pdf, save_elements
from ..security.acl import apply_policy, effective_policy
from ..schemas import DocumentInfo, Element
from ..stores import KINDS, VectorStore, create_store
from ..stores.file_store import archive_document, create_file_store
from ..stores.registry import DocumentRegistry

TFIDF_FILE = "tfidf.pkl"


def indexable(elements: list[Element]) -> list[Element]:
    """Le jeu de questions (role=evaluation) n'est JAMAIS indexé."""
    return [e for e in elements if e.role != "evaluation"]


def by_kind(elements: list[Element]) -> dict[str, list[Element]]:
    return {
        "text": elements,  # toutes les unités, y compris la description textuelle des figures
        "image": [e for e in elements if e.element_type == "figure" and e.image_path and Path(e.image_path).exists()],
    }


def _load_processed(settings: Settings, document_id: str) -> Optional[tuple[DocumentInfo, list[Element]]]:
    path = settings.processed_dir / f"{document_id}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return DocumentInfo(**data["document"]), [Element(**e) for e in data["elements"]]


def registry_for(settings: Settings) -> DocumentRegistry:
    return DocumentRegistry(settings.store_dir / "registry.sqlite")


def save_tfidf(settings: Settings, emb: TfidfTextEmbedder) -> None:
    emb.save(settings.store_dir / TFIDF_FILE)


def load_tfidf(settings: Settings) -> TfidfTextEmbedder:
    path = settings.store_dir / TFIDF_FILE
    if not path.exists():
        raise RuntimeError("Vocabulaire TF-IDF absent : lancez python scripts/index.py")
    return TfidfTextEmbedder.load(path)


def _encode(kind: str, elements: list[Element], text_emb, image_emb) -> np.ndarray:
    if kind == "text":
        return text_emb.encode([e.text for e in elements])
    images = [Path(e.image_path).read_bytes() for e in elements]
    return image_emb.encode_images(images, [e.text for e in elements])


def sync_corpus(settings: Optional[Settings] = None, backend: Optional[str] = None, mode: Optional[str] = None,
                force: bool = False, prune: bool = False, use_ocr: bool = True,
                store: Optional[VectorStore] = None) -> dict:
    settings = settings or get_settings()
    settings.ensure_dirs()
    store = store or create_store(settings, backend)
    registry = registry_for(settings)
    text_emb, image_emb, eff_mode, warnings = create_embedders(settings, mode)
    corpus_fitted = getattr(text_emb, "corpus_fitted", False)

    pdfs = settings.corpus_files()
    files = create_file_store(settings)
    report: dict = {"backend": store.backend, "mode": eff_mode, "text_embedder": text_emb.name,
                    "image_embedder": image_emb.name, "documents": {}, "warnings": list(warnings)}

    # ---- 1. Quels documents ont changé ? --------------------------------
    docs: dict[str, tuple[DocumentInfo, list[Element], bool]] = {}  # doc_id -> (info, éléments, changé ?)
    for pdf in pdfs:
        reg = registry.find_by_file(pdf.name)
        same_file = reg is not None and reg["file_hash"] == file_sha256(pdf)
        same_embedders = reg is not None and reg["text_embedder"] == text_emb.name \
            and reg["image_embedder"] == image_emb.name and reg["backend"] == store.backend
        cached = _load_processed(settings, reg["document_id"]) if reg else None
        if same_file and same_embedders and not force and cached is not None:
            # Étape 5 : la politique d'accès a-t-elle changé ? (sans ré-extraire le PDF)
            before = {e.element_id: e.content_hash for e in cached[1]}
            apply_policy(cached[0], cached[1], effective_policy(settings))
            policy_changed = any(before[e.element_id] != e.content_hash for e in cached[1])
            if policy_changed:
                save_elements(cached[0], cached[1], settings.processed_dir)
            docs[reg["document_id"]] = (cached[0], cached[1], policy_changed)
            continue
        info, elements = ingest_pdf(pdf, settings, use_ocr=use_ocr)
        docs[info.document_id] = (info, elements, True)

    any_change = any(changed for _, _, changed in docs.values())

    # ---- 2. Encodeur dépendant du corpus (TF-IDF) : ré-apprentissage global ----
    refit_all = False
    if corpus_fitted:
        tfidf_exists = (settings.store_dir / TFIDF_FILE).exists()
        if any_change or force or not tfidf_exists:
            all_texts = [e.text for _, els, _ in docs.values() for e in indexable(els)]
            if not all_texts:
                raise RuntimeError(f"Aucun PDF dans {settings.raw_dir}")
            text_emb.fit(all_texts)
            save_tfidf(settings, text_emb)
            refit_all = True
        else:
            fitted = load_tfidf(settings)
            text_emb.vectorizer, text_emb._fitted = fitted.vectorizer, True

    # ---- 3. Collections (création / recréation si encodeur ou dimension changent) ----
    dims = {"text": text_emb.encode(["sonde de dimension"]).shape[1],
            "image": image_emb.encode_text_queries(["sonde de dimension"]).shape[1]}
    recreated = {k: store.ensure(k, int(dims[k]), text_emb.name if k == "text" else image_emb.name) for k in KINDS}
    full_rewrite = refit_all or any(recreated.values())

    # ---- 4. Upsert / suppression élément par élément ---------------------
    for doc_id, (info, elements, changed) in docs.items():
        doc_report = {"status": "inchangé", "revision": info.revision}
        if changed or full_rewrite:
            doc_report["status"] = "indexé"
            for kind, kind_elems in by_kind(indexable(elements)).items():
                existing = store.hashes(kind, doc_id)
                to_write = kind_elems if full_rewrite else \
                    [e for e in kind_elems if existing.get(e.element_id) != e.content_hash]
                stale = sorted(set(existing) - {e.element_id for e in kind_elems})
                if to_write:
                    store.upsert(kind, to_write, _encode(kind, to_write, text_emb, image_emb))
                store.delete(kind, stale)
                doc_report[kind] = {
                    "ajoutés": sum(e.element_id not in existing for e in to_write),
                    "modifiés": sum(e.element_id in existing for e in to_write),
                    "inchangés": len(kind_elems) - len(to_write),
                    "ré-encodés (encodeur/vocabulaire changé)": len(to_write) if full_rewrite else 0,
                    "supprimés": len(stale),
                }
            registry.upsert(document_id=doc_id, revision=info.revision, title=info.title,
                            source_file=info.source_file, file_hash=info.file_hash, backend=store.backend,
                            text_embedder=text_emb.name, image_embedder=image_emb.name,
                            element_count=len(indexable(elements)), page_count=info.page_count,
                            warnings=info.warnings)
            doc_report["warnings"] = info.warnings
            # §3 : PDF original + images des figures archivés dans le stockage de fichiers (data/files)
            pdf = next((p for p in pdfs if p.name == info.source_file), None)
            if pdf is not None:
                doc_report["fichiers"] = archive_document(files, pdf, info, elements)
        report["documents"][doc_id] = doc_report

    # ---- 5. Documents retirés du dossier ---------------------------------
    if prune:
        present = {p.name for p in pdfs}
        for reg in registry.all():
            if reg["source_file"] not in present:
                for kind in KINDS:
                    store.delete(kind, list(store.hashes(kind, reg["document_id"])))
                registry.remove(reg["document_id"])
                report["documents"][reg["document_id"]] = {"status": "supprimé (fichier retiré)"}

    report["collections"] = {k: (vars(store.info(k)) if store.info(k) else None) for k in KINDS}
    registry.log_run(store.backend, eff_mode, report)
    (settings.store_dir / "last_sync.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                                       encoding="utf-8")
    return report
