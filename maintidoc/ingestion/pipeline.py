"""Ingestion complète d'un PDF : lecture -> structuration -> sauvegarde JSON."""
from __future__ import annotations

import hashlib
import json
from functools import partial
from pathlib import Path

from ..config import Settings, get_settings
from ..schemas import DocumentInfo, Element
from ..security.acl import apply_policy, effective_policy
from ..security.injection import flags_for
from ..security.privacy import scrub_pii
from .backends import read_pdf
from .ocr import ocr_page, ocr_with_confidence
from .structurer import Structurer


def ingest_pdf(pdf_path: Path, settings: Settings | None = None, use_ocr: bool = True) -> tuple[DocumentInfo, list[Element]]:
    settings = settings or get_settings()
    settings.ensure_dirs()
    pages, backend = read_pdf(pdf_path, backend=settings.pdf_backend, dpi=settings.figure_dpi)
    from .uploads import upload_meta

    imported = upload_meta(pdf_path)  # PDF importé depuis l'interface : identifiant « IMP-… » imposé
    structurer = Structurer(
        pdf_path=pdf_path,
        figures_dir=settings.processed_dir / "figures",
        backend=backend,
        ocr=partial(ocr_with_confidence, lang=settings.ocr_lang) if use_ocr else None,
        page_ocr=partial(ocr_page, lang=settings.ocr_lang) if use_ocr else None,
        max_chars=settings.chunk_max_chars,
        overlap=settings.chunk_overlap_chars,
        access_groups=settings.default_access_groups,
        equipment_type=settings.default_equipment_type,
        forced_document_id=imported["document_id"] if imported else None,
    )
    info, elements = structurer.run(pages)
    info.file_hash = file_sha256(pdf_path)
    info.warnings += govern(info, elements, settings)
    save_elements(info, elements, settings.processed_dir)
    return info, elements


def govern(info: DocumentInfo, elements: list[Element], settings: Settings) -> list[str]:
    """Étape 5 appliquée à l'ingestion : données personnelles masquées, analyse anti-injection, droits d'accès."""
    warnings: list[str] = []
    n_pii = 0
    for e in elements:
        e.text, n = scrub_pii(e.text)
        n_pii += n
        if e.ocr_text:
            e.ocr_text, n = scrub_pii(e.ocr_text)
            n_pii += n
        e.security_flags = flags_for(f"{e.text} {e.ocr_text or ''}")
    flagged = [e.label or e.element_id for e in elements if e.security_flags]
    if n_pii:
        warnings.append(f"{n_pii} donnée(s) personnelle(s) masquée(s) (e-mails, téléphones).")
    if flagged:
        warnings.append(f"Injection de prompt suspectée, élément(s) mis en quarantaine : {flagged}")
    warnings += apply_policy(info, elements, effective_policy(settings))  # recalcule aussi content_hash
    return warnings


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def save_elements(info: DocumentInfo, elements: list[Element], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{info.document_id}.json"
    payload = {"document": info.model_dump(), "elements": [e.model_dump() for e in elements]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_all_elements(processed_dir: Path) -> tuple[list[DocumentInfo], list[Element]]:
    docs, elements = [], []
    for path in sorted(Path(processed_dir).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "document" not in data:
            continue
        docs.append(DocumentInfo(**data["document"]))
        elements += [Element(**e) for e in data["elements"]]
    return docs, elements
