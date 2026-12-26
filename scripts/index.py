"""Étape 1 — Indexer (ou mettre à jour) le corpus dans la base vectorielle.

Usage :
    python scripts/index.py                         # base du .env (Qdrant embarqué par défaut), mise à jour incrémentale
    python scripts/index.py --backend pgvector      # PostgreSQL + pgvector (docker compose up -d postgres)
    python scripts/index.py --backend qdrant        # Qdrant (embarqué, ou serveur si QDRANT_URL est défini)
    python scripts/index.py --mode offline          # sans modèles (TF-IDF), pour tester vite
    python scripts/index.py --force                 # ré-indexation complète
    python scripts/index.py --prune                 # supprime de la base les PDF retirés de data/raw
    python scripts/index.py --status                # affiche le registre des documents
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maintidoc.config import get_settings  # noqa: E402
from maintidoc.indexing.sync import registry_for, sync_corpus  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="Indexation MaintiDoc (étape 1)")
    p.add_argument("--backend", choices=["qdrant", "pgvector", "local"])
    p.add_argument("--mode", choices=["auto", "models", "offline"])
    p.add_argument("--force", action="store_true")
    p.add_argument("--prune", action="store_true")
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--status", action="store_true")
    p.add_argument("--with-test-corpus", action="store_true",
                   help="index d'ÉVALUATION séparé (data/eval_index) : manuel du prof + corpus de test fictif")
    a = p.parse_args()
    settings = get_settings()
    if a.with_test_corpus:
        settings.use_evaluation_profile()
    print("Corpus :", ", ".join(f.name for f in settings.corpus_files()))
    if a.mode:
        settings.embedding_mode = a.mode
    if a.status:
        reg = registry_for(settings)
        print(json.dumps({"documents": reg.all(), "dernières exécutions": reg.runs(3)}, ensure_ascii=False, indent=2))
        return
    report = sync_corpus(settings, backend=a.backend, mode=a.mode, force=a.force, prune=a.prune, use_ocr=not a.no_ocr)
    print(f"Base : {report['backend']} | mode : {report['mode']} | texte : {report['text_embedder']} | "
          f"image : {report['image_embedder']}")
    for doc, r in report["documents"].items():
        print(f"  {doc} : {r['status']}", {k: v for k, v in r.items() if k in ("text", "image")} or "")
        for w in r.get("warnings", []):
            print(f"     [ATTENTION] {w}")
    for kind, info in report["collections"].items():
        print(f"  collection {kind} : {info}")
    for w in report["warnings"]:
        print(f"[ATTENTION] {w}")


if __name__ == "__main__":
    main()
