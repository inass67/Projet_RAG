"""Étape 1 du pipeline : extraire tous les PDF de data/raw/ vers data/processed/.

Usage :
    python scripts/ingest.py                 # tous les PDF de data/raw
    python scripts/ingest.py chemin/doc.pdf  # un PDF précis
    python scripts/ingest.py --no-ocr
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maintidoc.config import get_settings  # noqa: E402
from maintidoc.ingestion.pipeline import ingest_pdf  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingestion des PDF MaintiDoc")
    parser.add_argument("pdfs", nargs="*", type=Path)
    parser.add_argument("--no-ocr", action="store_true", help="désactive l'OCR des figures")
    args = parser.parse_args()

    settings = get_settings()
    pdfs = args.pdfs or sorted(settings.raw_dir.glob("*.pdf"))
    if not pdfs:
        sys.exit(f"Aucun PDF trouvé dans {settings.raw_dir}")
    for pdf in pdfs:
        info, elements = ingest_pdf(pdf, settings, use_ocr=not args.no_ocr)
        counts = Counter(e.element_type for e in elements)
        n_eval = sum(e.role == "evaluation" for e in elements)
        print(f"[OK] {pdf.name} -> {info.document_id} rév. {info.revision} ({info.page_count} pages, moteur {info.backend})")
        print(f"     éléments : {dict(counts)} ; dont {n_eval} réservés à l'évaluation (non indexés)")
        for w in info.warnings:
            print(f"     [ATTENTION] {w}")


if __name__ == "__main__":
    main()
