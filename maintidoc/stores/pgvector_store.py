"""Base vectorielle PostgreSQL + pgvector (choix de la figure d'architecture).

Lancement : docker compose up -d postgres   (image pgvector/pgvector:pg16)
Tables :
  maintidoc_text / maintidoc_image : une ligne par élément (vecteur + colonnes de provenance + payload JSONB)
  maintidoc_collections            : encodeur et dimension de chaque collection
La recherche utilise l'opérateur de distance cosinus `<=>` ; un index HNSW est créé
quand la dimension le permet (<= 2000).
"""
from __future__ import annotations

import json
import re
from typing import Optional

import numpy as np

from ..schemas import Element
from .base import CollectionInfo, Kind, SearchFilter, VectorStore, as_payload

HNSW_MAX_DIM = 2000


class PgVectorStore(VectorStore):
    backend = "pgvector"

    def __init__(self, dsn: str, prefix: str = "maintidoc") -> None:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", prefix):
            raise ValueError("Préfixe de table invalide")  # les noms de tables ne sont pas paramétrables en SQL
        super().__init__(prefix)
        import psycopg
        from pgvector.psycopg import register_vector

        self.conn = psycopg.connect(dsn, autocommit=True)
        self.conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(self.conn)
        self.meta_table = f"{prefix}_collections"
        self.conn.execute(f"""CREATE TABLE IF NOT EXISTS {self.meta_table} (
            name TEXT PRIMARY KEY, embedder TEXT NOT NULL, dim INTEGER NOT NULL,
            updated_at TIMESTAMPTZ DEFAULT now())""")

    # ------------------------------------------------------------------ #
    def info(self, kind: Kind) -> Optional[CollectionInfo]:
        row = self.conn.execute(f"SELECT embedder, dim FROM {self.meta_table} WHERE name = %s",
                                (self.collection(kind),)).fetchone()
        if row is None:
            return None
        count = self.conn.execute(f"SELECT count(*) FROM {self.collection(kind)}").fetchone()[0]
        return CollectionInfo(kind, row[0], int(row[1]), int(count))

    def create(self, kind: Kind, dim: int, embedder: str) -> None:
        t = self.collection(kind)
        self.conn.execute(f"DROP TABLE IF EXISTS {t}")
        self.conn.execute(f"""CREATE TABLE {t} (
            element_id TEXT PRIMARY KEY,
            embedding vector({int(dim)}) NOT NULL,
            document_id TEXT NOT NULL, revision TEXT, page INTEGER,
            element_type TEXT, label TEXT, section TEXT, role TEXT,
            equipment_type TEXT, access_groups TEXT[] NOT NULL,
            source_file TEXT, image_path TEXT, content_hash TEXT,
            payload JSONB NOT NULL,
            updated_at TIMESTAMPTZ DEFAULT now())""")
        self.conn.execute(f"CREATE INDEX ON {t} (document_id)")
        self.conn.execute(f"CREATE INDEX ON {t} USING gin (access_groups)")
        if dim <= HNSW_MAX_DIM:
            self.conn.execute(f"CREATE INDEX ON {t} USING hnsw (embedding vector_cosine_ops)")
        self.conn.execute(
            f"""INSERT INTO {self.meta_table} (name, embedder, dim) VALUES (%s, %s, %s)
                ON CONFLICT (name) DO UPDATE SET embedder = EXCLUDED.embedder, dim = EXCLUDED.dim, updated_at = now()""",
            (t, embedder, int(dim)))

    def upsert(self, kind: Kind, elements: list[Element], vectors: np.ndarray) -> None:
        t = self.collection(kind)
        sql = f"""INSERT INTO {t} (element_id, embedding, document_id, revision, page, element_type, label, section,
                    role, equipment_type, access_groups, source_file, image_path, content_hash, payload, updated_at)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb, now())
                  ON CONFLICT (element_id) DO UPDATE SET embedding=EXCLUDED.embedding, document_id=EXCLUDED.document_id,
                    revision=EXCLUDED.revision, page=EXCLUDED.page, element_type=EXCLUDED.element_type,
                    label=EXCLUDED.label, section=EXCLUDED.section, role=EXCLUDED.role,
                    equipment_type=EXCLUDED.equipment_type, access_groups=EXCLUDED.access_groups,
                    source_file=EXCLUDED.source_file, image_path=EXCLUDED.image_path,
                    content_hash=EXCLUDED.content_hash, payload=EXCLUDED.payload, updated_at=now()"""
        with self.conn.cursor() as cur:
            cur.executemany(sql, [
                (e.element_id, np.asarray(v, np.float32), e.document_id, e.revision, e.page, e.element_type, e.label,
                 e.section, e.role, e.equipment_type, list(e.access_groups), e.source_file, e.image_path,
                 e.content_hash, json.dumps(as_payload(e), ensure_ascii=False))
                for e, v in zip(elements, vectors)])

    def delete(self, kind: Kind, element_ids: list[str]) -> None:
        if element_ids:
            self.conn.execute(f"DELETE FROM {self.collection(kind)} WHERE element_id = ANY(%s)", (list(element_ids),))

    def hashes(self, kind: Kind, document_id: str) -> dict[str, str]:
        if self.info(kind) is None:
            return {}
        rows = self.conn.execute(f"SELECT element_id, content_hash FROM {self.collection(kind)} WHERE document_id = %s",
                                 (document_id,)).fetchall()
        return {r[0]: r[1] or "" for r in rows}

    @staticmethod
    def _where(flt: Optional[SearchFilter]) -> tuple[str, list]:
        clauses, params = [], []
        if flt is not None:
            if flt.roles:
                clauses.append("role = ANY(%s)")
                params.append(list(flt.roles))
            if flt.access_groups is not None:
                clauses.append("access_groups && %s")  # intersection non vide entre tableaux
                params.append(list(flt.access_groups))
            if flt.equipment_type:
                clauses.append("equipment_type = ANY(%s)")  # + documents importés par l'utilisateur
                params.append([flt.equipment_type, "IMPORTE"])
            if flt.document_ids:
                clauses.append("document_id = ANY(%s)")
                params.append(list(flt.document_ids))
            if flt.element_types:
                clauses.append("element_type = ANY(%s)")
                params.append(list(flt.element_types))
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def search(self, kind: Kind, vector: np.ndarray, k: int, flt: Optional[SearchFilter] = None
               ) -> list[tuple[Element, float]]:
        q = np.asarray(vector, np.float32).reshape(-1)
        if self.info(kind) is None or not np.any(q):
            return []
        where, params = self._where(flt)
        rows = self.conn.execute(
            f"SELECT payload, 1 - (embedding <=> %s) AS score FROM {self.collection(kind)}{where} "
            f"ORDER BY embedding <=> %s LIMIT %s", [q, *params, q, int(k)]).fetchall()
        return [(Element(**(r[0] if isinstance(r[0], dict) else json.loads(r[0]))), float(r[1]))
                for r in rows if r[1] > 0]

    def all_elements(self, kind: Kind, flt: Optional[SearchFilter] = None) -> list[Element]:
        if self.info(kind) is None:
            return []
        where, params = self._where(flt)
        rows = self.conn.execute(f"SELECT payload FROM {self.collection(kind)}{where}", params).fetchall()
        return [Element(**(r[0] if isinstance(r[0], dict) else json.loads(r[0]))) for r in rows]

    def close(self) -> None:
        self.conn.close()
