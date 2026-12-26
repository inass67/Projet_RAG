"""Étape 6 — Évaluation complète sur le jeu de ~150 scénarios.

Usage :
    python scripts/run_evaluation.py                     # construit le jeu (si absent) puis l'exécute
    python scripts/run_evaluation.py --rebuild           # régénère scénarios + photos
    python scripts/run_evaluation.py --reranker adapted  # avec le reranker adapté (fine-tuning)
    python scripts/run_evaluation.py --category injection
Sorties : data/eval/report.json, docs/rapports/RAPPORT_EVALUATION.md, run MLflow (ou data/eval/runs/).
"""
from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.simplefilter("ignore")

from maintidoc.config import ROOT, get_settings  # noqa: E402
from maintidoc.evaluation import dataset  # noqa: E402
from maintidoc.evaluation.runner import ScenarioRunner, markdown_report  # noqa: E402
from maintidoc.observability.tracking import log_run  # noqa: E402
from maintidoc.retrieval.retriever import HybridRetriever  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--reranker", choices=["auto", "model", "lexical", "none", "adapted"])
    p.add_argument("--category")
    p.add_argument("--no-multimodal", action="store_true")
    p.add_argument("--out", default=str(ROOT / "data" / "eval" / "report.json"))
    a = p.parse_args()

    settings = get_settings().use_evaluation_profile()  # index séparé : manuel du prof + corpus de test fictif
    settings.mcp_transport = "local"  # base MCP neuve par scénario (le protocole stdio est testé à part)
    if a.reranker:
        settings.reranker_mode = a.reranker
    path = dataset.EVAL_DIR / "scenarios.jsonl"
    if a.rebuild or not path.exists():
        dataset.save(dataset.build(settings.processed_dir), path)
    scenarios = dataset.load(path)
    if a.category:
        scenarios = [s for s in scenarios if s["category"] == a.category]

    from maintidoc.indexing.sync import sync_corpus

    sync_corpus(settings)  # incrémental : ne ré-encode que ce qui a changé
    retriever = HybridRetriever.load(settings, reranker_mode=a.reranker)
    runner = ScenarioRunner(settings, retriever)
    report = runner.run(scenarios, multimodal=not a.no_multimodal)
    agent, _ = runner._agent("versions")
    versions = agent.nodes.versions()
    report["versions"] = versions

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    # rapport officiel : docs/rapports/RAPPORT_EVALUATION.md ; variantes (catégorie, reranker) : data/eval/
    md = (ROOT / "docs" / "rapports" / "RAPPORT_EVALUATION.md") if not a.category and not a.reranker else \
        (ROOT / "data" / "eval" / f"RAPPORT_EVALUATION_{a.category or a.reranker}.md")
    md.parent.mkdir(exist_ok=True)
    md.write_text(markdown_report(report, versions), encoding="utf-8")
    run = log_run(f"evaluation-{a.reranker or settings.reranker_mode}", {**versions, "n": len(scenarios)},
                  {k: report[k] for k in ("global_pass_rate", "retrieval", "answers", "citations", "uncertainty",
                                          "tools", "security", "performance")}, [out, md])

    print(f"{report['n_scenarios']} scénarios — réussite globale {report['global_pass_rate']:.1%}")
    for cat, c in report["categories"].items():
        print(f"  {cat:<13} n={c['n']:<3} réussite={c['pass_rate']:.1%}  p95={c['latency']['p95_s']}s")
    for k in ("retrieval", "answers", "citations", "uncertainty", "tools", "security", "multimodal", "performance"):
        print(f"  {k:<12} {report[k]}")
    print("  causes d'échec :", report["failure_causes"])
    print(f"Rapport : {out.relative_to(ROOT)} et {md.relative_to(ROOT)} | suivi : {run}")


if __name__ == "__main__":
    main()
