"""Étape 6 — Fine-tuning ciblé du reranker et comparaison SANS / D'ORIGINE / ADAPTÉ (sujet §5).

Usage :
    python scripts/finetune_reranker.py                        # auto : cross-encoder si GPU + sentence-transformers,
                                                               #        sinon variante légère (CPU)
    python scripts/finetune_reranker.py --method crossencoder  # fine-tuning de BAAI/bge-reranker-v2-m3 (GPU conseillé)
    python scripts/finetune_reranker.py --method lite          # régression logistique par paires (quelques secondes)
    python scripts/finetune_reranker.py --compare-only         # ne ré-entraîne pas, compare seulement

Étapes : 1) triplets vérifiés (800-1500) séparés par document/section/famille ; 2) entraînement sur train,
choix des hyperparamètres sur val ; 3) mesure sur TEST uniquement : nDCG@5, MRR@10, Recall@5 et précision par
paire (positif classé devant le négatif difficile) ; 4) modèle + métadonnées dans models/reranker-adapted/ ;
5) run MLflow. Le rapport présente les résultats observés, Y COMPRIS si l'adaptation n'apporte rien.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import warnings
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.simplefilter("ignore")

from maintidoc.config import ROOT, get_settings  # noqa: E402
from maintidoc.evaluation.reranker_data import build_triples, load_split, save_splits  # noqa: E402
from maintidoc.ingestion.pipeline import load_all_elements  # noqa: E402
from maintidoc.observability.tracking import log_run  # noqa: E402
from maintidoc.retrieval.learned_reranker import LearnedFeatureReranker, train_feature_reranker  # noqa: E402
from maintidoc.retrieval.reranker import LexicalReranker, NoReranker, create_reranker  # noqa: E402
from maintidoc.retrieval.retriever import HybridRetriever, RetrievalConfig  # noqa: E402

DATA = ROOT / "data" / "eval" / "reranker"
ALL_GROUPS = ["maintenance", "reseau"]


def ranking_metrics(retriever, questions: list[tuple[str, str]], reranker, evidence: bool = False) -> dict:
    retriever.reranker = reranker
    cfg = RetrievalConfig(evidence=evidence, rerank=not isinstance(reranker, NoReranker))
    rec, ndcg, mrr = [], [], []
    for q, pos_id in questions:
        hits, _ = retriever.search(q, k=10, user_groups=ALL_GROUPS, config=cfg)
        ids = [h.element.element_id for h in hits]
        rank = ids.index(pos_id) + 1 if pos_id in ids else None
        rec.append(1.0 if rank and rank <= 5 else 0.0)
        ndcg.append(1 / math.log2(rank + 1) if rank and rank <= 5 else 0.0)
        mrr.append(1 / rank if rank and rank <= 10 else 0.0)
    return {"recall@5": round(mean(rec), 3), "ndcg@5": round(mean(ndcg), 3), "mrr@10": round(mean(mrr), 3),
            "n_questions": len(questions)}


def pairwise_accuracy(triples: list[dict], elements: dict, reranker) -> float:
    ok = 0
    for t in triples:
        sp, sn = reranker.score(t["question"], [elements[t["positive_id"]], elements[t["negative_id"]]], [1.0, 1.0])
        ok += sp > sn
    return round(ok / len(triples), 3) if triples else 0.0


def finetune_crossencoder(train: list[dict], val: list[dict], base: str, out: Path, epochs: int, batch: int) -> Path:
    """Fine-tuning réel du cross-encoder (sentence-transformers). Nécessite torch ; GPU fortement conseillé."""
    from sentence_transformers import CrossEncoder, InputExample
    from torch.utils.data import DataLoader

    model = CrossEncoder(base, num_labels=1, max_length=384)
    examples = []
    for t in train:
        examples += [InputExample(texts=[t["question"], t["positive"]], label=1.0),
                     InputExample(texts=[t["question"], t["negative"]], label=0.0)]
    loader = DataLoader(examples, shuffle=True, batch_size=batch)
    model.fit(train_dataloader=loader, epochs=epochs, warmup_steps=max(1, int(0.1 * len(loader) * epochs)),
              optimizer_params={"lr": 2e-5}, show_progress_bar=True)
    out.mkdir(parents=True, exist_ok=True)
    model.save(str(out))
    (out / "maintidoc_meta.json").write_text(json.dumps({"base_model": base, "epochs": epochs, "batch": batch,
                                                         "n_train_triples": len(train), "lr": 2e-5}, indent=2))
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--method", choices=["auto", "crossencoder", "lite"], default="auto")
    p.add_argument("--epochs", type=int, default=2)
    p.add_argument("--batch", type=int, default=8)
    p.add_argument("--compare-only", action="store_true")
    p.add_argument("--rebuild-data", action="store_true")
    a = p.parse_args()

    settings = get_settings().use_evaluation_profile()  # index séparé : manuel du prof + corpus de test fictif
    from maintidoc.indexing.sync import sync_corpus

    sync_corpus(settings)
    _, elements_list = load_all_elements(settings.processed_dir)
    elements = {e.element_id: e for e in elements_list}
    if a.rebuild_data or not (DATA / "train.jsonl").exists():
        summary = save_splits(build_triples(elements_list), DATA)
    else:
        summary = json.loads((DATA / "summary.json").read_text())
    train, val, test = (load_split(DATA, s) for s in ("train", "val", "test"))
    print(f"Triplets : {summary}")

    method = a.method
    if method == "auto":
        try:
            import torch  # noqa: F401
            import sentence_transformers  # noqa: F401

            method = "crossencoder" if torch.cuda.is_available() else "lite"
        except ImportError:
            method = "lite"
    out_dir = settings.adapted_reranker_dir
    t0 = time.time()
    info: dict = {"method": method}
    if not a.compare_only:
        if method == "crossencoder":
            finetune_crossencoder(train, val, settings.reranker_model, out_dir, a.epochs, a.batch)
            info.update(base_model=settings.reranker_model, epochs=a.epochs)
        else:
            best = None
            for C in (0.1, 0.3, 1.0, 3.0, 10.0):  # hyperparamètre choisi sur VALIDATION
                model = train_feature_reranker(train, elements, C=C, version="v1")
                acc = pairwise_accuracy(val, elements, model)
                print(f"  C={C:<5} précision par paire (val) = {acc}")
                if best is None or acc > best[0]:
                    best = (acc, C, model)
            model = best[2]
            T = model.calibrate(val, elements)  # échelle des scores compatible avec la sélection des preuves
            model.meta.update(val_pairwise_accuracy=best[0], trained_at=time.strftime("%Y-%m-%d %H:%M"))
            info["temperature"] = round(T, 4)
            model.save(out_dir / "feature_reranker.pkl")
            info.update(C=best[1], val_pairwise_accuracy=best[0], weights=model.explain())
    info["train_seconds"] = round(time.time() - t0, 1)

    # ---- Comparaison sur TEST uniquement --------------------------------
    retriever = HybridRetriever.load(settings)
    adapted, warns = create_reranker(settings, "adapted")
    if settings.embedding_mode == "offline" or retriever.mode == "offline":
        base, base_name = LexicalReranker(), "d'origine (repli lexical : bge-reranker-v2-m3 indisponible hors-ligne)"
    else:
        base, base_name = create_reranker(settings, "model")[0], f"d'origine ({settings.reranker_model})"
    test_questions = sorted({(t["question"], t["positive_id"]) for t in test})
    results = {}
    for name, rr in [("sans reranker", NoReranker()), (base_name, base), (f"adapté ({adapted.name})", adapted)]:
        m = ranking_metrics(retriever, test_questions, rr)
        m["pairwise_accuracy_hard_negatives"] = pairwise_accuracy(test, elements, rr) \
            if not isinstance(rr, NoReranker) else None
        m["with_evidence_selection"] = ranking_metrics(retriever, test_questions, rr, evidence=True)
        results[name] = m
    cross = [t for t in test if t["positive_family"] != t["negative_family"]]
    results["_cross_family_pairwise"] = {"base": pairwise_accuracy(cross, elements, base),
                                         "adapted": pairwise_accuracy(cross, elements, adapted), "n": len(cross)}

    print(f"\nComparaison sur le jeu de TEST ({len(test_questions)} questions, {len(test)} triplets) :")
    print(f"{'Reranker':<75} {'R@5':>6} {'nDCG@5':>7} {'MRR@10':>7} {'paires':>7}")
    for name, m in results.items():
        if name.startswith("_"):
            continue
        print(f"{name:<75} {m['recall@5']:>6} {m['ndcg@5']:>7} {m['mrr@10']:>7} "
              f"{m['pairwise_accuracy_hard_negatives'] if m['pairwise_accuracy_hard_negatives'] is not None else '-':>7}")
    print("Avec la sélection des preuves (pipeline complet) :",
          {n: (m["with_evidence_selection"]["recall@5"], m["with_evidence_selection"]["mrr@10"])
           for n, m in results.items() if not n.startswith("_")})
    print("Négatifs d'une AUTRE famille (ex. TMP-01 vs AL-01) :", results["_cross_family_pairwise"])
    if "weights" in info:
        print("Poids appris (les plus influents) :", dict(list(info["weights"].items())[:6]))
    report = {"data": summary, "training": info, "test_results": results, "warnings": warns}
    out = ROOT / "data" / "eval" / "reranker_comparison.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    run = log_run(f"reranker-{method}", {"method": method, **{k: v for k, v in info.items() if k != "weights"}},
                  {"test": {k: v for k, v in results.items() if not k.startswith("_")}}, [out])
    print(f"Résultats : {out.relative_to(ROOT)} | suivi : {run}")


if __name__ == "__main__":
    main()
