"""Évaluation comparative de la recherche sur Q01–Q12 (avant / après chaque amélioration).

Configurations comparées (ablation) :
  A. État actuel   : dense + image + RRF                 (sans BM25, sans reranker, sans sélection)
  B. + BM25        : recherche hybride
  C. + reranker    : hybride + reranker multilingue
  D. complet       : hybride + reranker + sélection des preuves

Usage :
    python scripts/evaluate.py
Résultats : data/eval/retrieval_comparison.json (à présenter en soutenance).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maintidoc.config import get_settings  # noqa: E402
from maintidoc.evaluation.metrics import mrr_at_k, ndcg_at_k, recall_at_k  # noqa: E402
from maintidoc.ingestion.pipeline import load_all_elements  # noqa: E402
from maintidoc.retrieval.retriever import HybridRetriever, RetrievalConfig  # noqa: E402

CONFIGS = {
    "A. État actuel (dense+image)": RetrievalConfig.baseline(),
    "B. + BM25 (hybride)": RetrievalConfig(dense=True, bm25=True, image=True, rerank=False, evidence=False),
    "C. + reranker": RetrievalConfig(dense=True, bm25=True, image=True, rerank=True, evidence=False),
    "D. + sélection des preuves": RetrievalConfig(),
}


def load_questions(elements) -> list[dict]:
    out = []
    for e in elements:
        if e.role != "evaluation" or e.element_type != "table_row" or not e.table_rows:
            continue
        data = dict(zip([h.lower() for h in e.table_rows[0]], e.table_rows[1]))
        if data.get("id") and data.get("question") and data.get("source attendue"):
            out.append({"id": data["id"], "question": data["question"],
                        "expected": [x.strip() for x in re.split(r",", data["source attendue"]) if x.strip()]})
    return sorted(out, key=lambda q: q["id"])


def main() -> None:
    settings = get_settings()
    _, elements = load_all_elements(settings.processed_dir)
    questions = load_questions(elements)
    retriever = HybridRetriever.load(settings)
    corpus = retriever.corpus
    print("Recherche :", retriever.describe(), "\n")

    results = {}
    for name, cfg in CONFIGS.items():
        rows = []
        for q in questions:
            # évaluation « en situation » : questions du manuel SAN posées par un technicien du groupe maintenance
            hits, _ = retriever.search(q["question"], k=10, config=cfg, user_groups=["maintenance"])
            ranked = [h.element for h in hits]
            rows.append({"id": q["id"], "top5": [e.label or e.element_id for e in ranked[:5]],
                         "recall@5": recall_at_k(ranked, q["expected"], 5),
                         "ndcg@5": ndcg_at_k(ranked, q["expected"], 5, corpus),
                         "mrr@10": mrr_at_k(ranked, q["expected"], 10)})
        summary = {m: round(mean(r[m] for r in rows), 3) for m in ("recall@5", "ndcg@5", "mrr@10")}
        results[name] = {"summary": summary, "questions": rows}

    print(f"{'Configuration':<32} {'Recall@5':>9} {'nDCG@5':>8} {'MRR@10':>8}")
    for name, r in results.items():
        s = r["summary"]
        print(f"{name:<32} {s['recall@5']:>9.3f} {s['ndcg@5']:>8.3f} {s['mrr@10']:>8.3f}")
    print("\nDétail (configuration D) :")
    exp = {q["id"]: q["expected"] for q in questions}
    for r in results["D. + sélection des preuves"]["questions"]:
        print(f"  {r['id']} R@5={r['recall@5']:.2f} MRR={r['mrr@10']:.2f}  attendu {exp[r['id']]} -> {r['top5']}")

    out = settings.processed_dir.parent / "eval"
    out.mkdir(parents=True, exist_ok=True)
    (out / "retrieval_comparison.json").write_text(json.dumps(
        {"retriever": retriever.describe(), "questions": questions, "results": results},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRésultats enregistrés dans {out / 'retrieval_comparison.json'}")


if __name__ == "__main__":
    main()
