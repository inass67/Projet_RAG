"""Documents PDF importés par un utilisateur depuis l'interface (en plus du manuel par défaut).

Règles :
  - le manuel du professeur (data/raw) reste le document par défaut, visible par le groupe « maintenance » ;
  - un PDF importé reçoit son propre identifiant « IMP-<utilisateur>-<empreinte> » : il ne peut jamais remplacer
    ni modifier un document officiel, même s'il contient « SAN-MAN-001 » sur sa page de garde ;
  - il n'est visible QUE par la personne qui l'a importé (groupe personnel « perso:<utilisateur> ») ;
  - il passe par la même gouvernance que le corpus (données personnelles masquées, analyse anti-injection)
    et il est marqué « non vérifié » (trusted = false) ;
  - contrôles à l'import : vrai fichier PDF, taille et nombre de pages limités, nom de fichier nettoyé.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional

from ..config import Settings

MAX_UPLOAD_MB = 30
MAX_PAGES = 200
META_SUFFIX = ".meta.json"


class UploadError(ValueError):
    """Fichier refusé (format, taille, nombre de pages)."""


def personal_group(user_id: str) -> str:
    return f"perso:{user_id}"


def uploads_dir(settings: Settings) -> Path:
    return settings.raw_dir.parent / "uploads"


def _slug(text: str, n: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return (s or "document")[:n]


def _page_count(data: bytes) -> Optional[int]:
    try:
        import fitz  # PyMuPDF

        with fitz.open(stream=data, filetype="pdf") as doc:
            return doc.page_count
    except ImportError:
        return None
    except Exception as exc:  # PDF illisible ou corrompu
        raise UploadError(f"PDF illisible : {exc}") from exc


def save_upload(settings: Settings, user_id: str, filename: str, data: bytes) -> dict:
    """Vérifie puis enregistre le PDF dans data/uploads/<utilisateur>/ avec ses métadonnées d'accès."""
    if not data.startswith(b"%PDF"):
        raise UploadError("Le fichier n'est pas un PDF.")
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise UploadError(f"PDF trop volumineux (maximum {MAX_UPLOAD_MB} Mo).")
    pages = _page_count(data)
    if pages is not None and pages > MAX_PAGES:
        raise UploadError(f"PDF trop long ({pages} pages, maximum {MAX_PAGES}).")
    digest = hashlib.sha256(data).hexdigest()
    document_id = f"IMP-{_slug(user_id, 20).upper()}-{digest[:8].upper()}"
    folder = uploads_dir(settings) / _slug(user_id, 40)
    folder.mkdir(parents=True, exist_ok=True)
    pdf = folder / f"{document_id}_{_slug(Path(filename).stem)}.pdf"
    pdf.write_bytes(data)
    meta = {"document_id": document_id, "owner": user_id, "filename": Path(filename).name,
            "sha256": digest, "pages": pages}
    pdf.with_name(pdf.name + META_SUFFIX).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**meta, "path": str(pdf)}


def upload_meta(pdf: Path) -> Optional[dict]:
    meta = Path(pdf).with_name(Path(pdf).name + META_SUFFIX)
    if not meta.exists():
        return None
    return json.loads(meta.read_text(encoding="utf-8"))


def uploaded_pdfs(settings: Settings) -> list[Path]:
    root = uploads_dir(settings)
    return sorted(p for p in root.glob("*/*.pdf") if upload_meta(p)) if root.exists() else []


def list_uploads(settings: Settings, user_id: str) -> list[dict]:
    return [{**m, "path": str(p)} for p in uploaded_pdfs(settings) if (m := upload_meta(p)) and m["owner"] == user_id]


def remove_upload(settings: Settings, user_id: str, document_id: str) -> bool:
    for p in uploaded_pdfs(settings):
        m = upload_meta(p)
        if m and m["owner"] == user_id and m["document_id"] == document_id:
            p.with_name(p.name + META_SUFFIX).unlink(missing_ok=True)
            p.unlink(missing_ok=True)
            return True
    return False


def upload_policies(settings: Settings) -> dict:
    """Politique d'accès des documents importés (fusionnée avec config/document_acl.yaml)."""
    out = {}
    for p in uploaded_pdfs(settings):
        m = upload_meta(p)
        out[m["document_id"]] = {"access_groups": [personal_group(m["owner"])], "equipment_type": "IMPORTE",
                                 "equipment_family": "document_importe", "classification": "importe_non_verifie",
                                 "trusted": False}
    return out
