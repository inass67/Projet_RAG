"""Registre des documents indexés (métadonnées au niveau DOCUMENT).

Permet la persistance et la mise à jour incrémentale :
  - on retient l'empreinte SHA-256 du fichier PDF : fichier inchangé -> rien à refaire ;
  - on retient la révision, les encodeurs utilisés, le nombre d'éléments et la date ;
  - un document retiré du dossier peut être supprimé de la base (--prune).
Stockage : SQLite (fichier data/store/registry.sqlite), sans serveur.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    document_id   TEXT PRIMARY KEY,
    revision      TEXT,
    title         TEXT,
    source_file   TEXT,
    file_hash     TEXT,
    backend       TEXT,
    text_embedder TEXT,
    image_embedder TEXT,
    element_count INTEGER,
    page_count    INTEGER,
    warnings      TEXT,
    indexed_at    TEXT
);
CREATE TABLE IF NOT EXISTS index_runs (
    run_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, backend TEXT, mode TEXT, report TEXT
);
"""


class DocumentRegistry:
    def __init__(self, path: Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def get(self, document_id: str) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM documents WHERE document_id = ?", (document_id,)).fetchone()
        return dict(row) if row else None

    def find_by_file(self, source_file: str) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM documents WHERE source_file = ?", (source_file,)).fetchone()
        return dict(row) if row else None

    def all(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM documents ORDER BY document_id")]

    def upsert(self, *, document_id: str, revision: str, title: str, source_file: str, file_hash: str, backend: str,
               text_embedder: str, image_embedder: str, element_count: int, page_count: int,
               warnings: list[str]) -> None:
        self.conn.execute(
            """INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(document_id) DO UPDATE SET revision=excluded.revision, title=excluded.title,
               source_file=excluded.source_file, file_hash=excluded.file_hash, backend=excluded.backend,
               text_embedder=excluded.text_embedder, image_embedder=excluded.image_embedder,
               element_count=excluded.element_count, page_count=excluded.page_count,
               warnings=excluded.warnings, indexed_at=excluded.indexed_at""",
            (document_id, revision, title, source_file, file_hash, backend, text_embedder, image_embedder,
             element_count, page_count, json.dumps(warnings, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat()))
        self.conn.commit()

    def remove(self, document_id: str) -> None:
        self.conn.execute("DELETE FROM documents WHERE document_id = ?", (document_id,))
        self.conn.commit()

    def log_run(self, backend: str, mode: str, report: dict) -> None:
        self.conn.execute("INSERT INTO index_runs (started_at, backend, mode, report) VALUES (?,?,?,?)",
                          (datetime.now(timezone.utc).isoformat(), backend, mode, json.dumps(report, ensure_ascii=False)))
        self.conn.commit()

    def runs(self, limit: int = 10) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM index_runs ORDER BY run_id DESC LIMIT ?", (limit,))]
