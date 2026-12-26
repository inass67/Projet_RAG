"""Stockage local persistant (numpy + JSON) avec upsert/suppression.

Utilisé pour les tests et quand aucune base n'est disponible. Contrairement à
l'index de l'État actuel, il sait mettre à jour un élément sans tout reconstruire.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import numpy as np

from ..schemas import Element
from .base import CollectionInfo, Kind, SearchFilter, VectorStore


class LocalStore(VectorStore):
    backend = "local"

    def __init__(self, directory: Path, prefix: str = "maintidoc") -> None:
        super().__init__(prefix)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, dict] = {}

    def _dir(self, kind: Kind) -> Path:
        return self.directory / self.collection(kind)

    def _load(self, kind: Kind) -> Optional[dict]:
        name = self.collection(kind)
        d = self._dir(kind)
        if not (d / "meta.json").exists():
            return None
        mtime = (d / "elements.json").stat().st_mtime_ns if (d / "elements.json").exists() else 0
        if name in self._cache and self._cache[name].get("_mtime") == mtime:
            return self._cache[name]  # cache valide tant que le fichier n'a pas changé (autre processus)
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        elements = [Element(**x) for x in json.loads((d / "elements.json").read_text(encoding="utf-8"))]
        vectors = np.load(d / "vectors.npy") if (d / "vectors.npy").exists() else np.zeros((0, meta["dim"]), np.float32)
        data = {"meta": meta, "elements": elements, "vectors": vectors.astype(np.float32), "_mtime": mtime}
        self._cache[name] = data
        return data

    def _save(self, kind: Kind, data: dict) -> None:
        d = self._dir(kind)
        d.mkdir(parents=True, exist_ok=True)
        (d / "meta.json").write_text(json.dumps(data["meta"], indent=2), encoding="utf-8")
        (d / "elements.json").write_text(
            json.dumps([e.model_dump() for e in data["elements"]], ensure_ascii=False), encoding="utf-8")
        np.save(d / "vectors.npy", data["vectors"])
        data["_mtime"] = (d / "elements.json").stat().st_mtime_ns
        self._cache[self.collection(kind)] = data

    # ------------------------------------------------------------------ #
    def info(self, kind: Kind) -> Optional[CollectionInfo]:
        data = self._load(kind)
        if data is None:
            return None
        return CollectionInfo(kind, data["meta"]["embedder"], data["meta"]["dim"], len(data["elements"]))

    def create(self, kind: Kind, dim: int, embedder: str) -> None:
        self._save(kind, {"meta": {"embedder": embedder, "dim": dim},
                          "elements": [], "vectors": np.zeros((0, dim), np.float32)})

    def upsert(self, kind: Kind, elements: list[Element], vectors: np.ndarray) -> None:
        data = self._load(kind)
        if data is None:
            raise RuntimeError(f"Collection {self.collection(kind)} absente : appelez ensure() d'abord")
        index = {e.element_id: i for i, e in enumerate(data["elements"])}
        vecs = data["vectors"]
        new_elems, new_vecs = list(data["elements"]), [v for v in vecs]
        for e, v in zip(elements, np.asarray(vectors, np.float32)):
            if e.element_id in index:
                new_elems[index[e.element_id]] = e
                new_vecs[index[e.element_id]] = v
            else:
                index[e.element_id] = len(new_elems)
                new_elems.append(e)
                new_vecs.append(v)
        data["elements"] = new_elems
        data["vectors"] = np.vstack(new_vecs).astype(np.float32) if new_vecs else vecs
        self._save(kind, data)

    def delete(self, kind: Kind, element_ids: list[str]) -> None:
        data = self._load(kind)
        if data is None or not element_ids:
            return
        drop = set(element_ids)
        keep = [i for i, e in enumerate(data["elements"]) if e.element_id not in drop]
        data["elements"] = [data["elements"][i] for i in keep]
        data["vectors"] = data["vectors"][keep] if keep else np.zeros((0, data["meta"]["dim"]), np.float32)
        self._save(kind, data)

    def hashes(self, kind: Kind, document_id: str) -> dict[str, str]:
        data = self._load(kind)
        if data is None:
            return {}
        return {e.element_id: e.content_hash for e in data["elements"] if e.document_id == document_id}

    def search(self, kind: Kind, vector: np.ndarray, k: int, flt: Optional[SearchFilter] = None
               ) -> list[tuple[Element, float]]:
        data = self._load(kind)
        if data is None or not len(data["elements"]):
            return []
        q = np.asarray(vector, np.float32).reshape(-1)
        if not np.any(q):
            return []
        scores = data["vectors"] @ q
        out = []
        for i in np.argsort(-scores):
            e = data["elements"][i]
            if flt and not flt.accepts(e):
                continue
            if scores[i] <= 0:
                break
            out.append((e, float(scores[i])))
            if len(out) >= k:
                break
        return out

    def all_elements(self, kind: Kind, flt: Optional[SearchFilter] = None) -> list[Element]:
        data = self._load(kind)
        if data is None:
            return []
        return [e for e in data["elements"] if flt is None or flt.accepts(e)]
