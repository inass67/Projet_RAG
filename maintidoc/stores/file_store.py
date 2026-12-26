"""Stockage des FICHIERS (PDF originaux, images des figures) — étiquette 1 « persistance et mise à jour ».

LocalFileStore : dossier data/files/ (volume persistant « appdata » dans Docker Compose).
L'interface FileStore permet de brancher un autre stockage sans toucher au reste du code.

Clés : <document_id>/<révision>/source/<fichier.pdf>  et  <document_id>/<révision>/figures/<image.png>
-> les versions successives d'un document coexistent (versionnement du corpus, sujet §11.4).
Les images originales restent ainsi disponibles pour le modèle vision-langage (sujet §4.1), même si le cache
local data/processed est supprimé : l'API les relit à l'ouverture (avec contrôle d'accès).
"""
from __future__ import annotations

import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path

from ..config import Settings


class FileStore(ABC):
    backend = "abstract"

    @abstractmethod
    def put(self, key: str, path: Path) -> str: ...

    @abstractmethod
    def get(self, key: str) -> bytes: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    def uri(self, key: str) -> str:
        return f"{self.backend}://{key}"


class LocalFileStore(FileStore):
    backend = "local"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:  # aucune clé ne peut sortir du dossier (« ../ »)
            raise ValueError("clé de fichier invalide")
        return p

    def put(self, key: str, path: Path) -> str:
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists() or dest.stat().st_size != Path(path).stat().st_size:
            shutil.copyfile(path, dest)
        return self.uri(key)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def exists(self, key: str) -> bool:
        return self._path(key).exists()


def create_file_store(settings: Settings) -> FileStore:
    return LocalFileStore(Path(os.environ.get("MAINTIDOC_FILES_DIR", str(settings.processed_dir.parent / "files"))))


def source_key(document_id: str, revision: str, filename: str) -> str:
    return f"{document_id}/{revision}/source/{Path(filename).name}"


def figure_key(document_id: str, revision: str, image_path: str) -> str:
    return f"{document_id}/{revision}/figures/{Path(image_path).name}"


def archive_document(store: FileStore, pdf_path: Path, info, elements) -> dict:
    """Envoie le PDF original et les images des figures dans le stockage de fichiers."""
    uris = {"source": store.put(source_key(info.document_id, info.revision, pdf_path.name), pdf_path), "figures": 0}
    for e in elements:
        if e.image_path and Path(e.image_path).exists():
            store.put(figure_key(e.document_id, e.revision, e.image_path), Path(e.image_path))
            uris["figures"] += 1
    return uris


def restore_image(store: FileStore, element) -> bytes:
    """Image d'une figure : cache local s'il existe, sinon stockage de fichiers (data/files)."""
    if element.image_path and Path(element.image_path).exists():
        return Path(element.image_path).read_bytes()
    return store.get(figure_key(element.document_id, element.revision, element.image_path or ""))

