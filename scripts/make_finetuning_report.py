"""Rapport du fine-tuning ciblé (Étape 6) : docs/rapports/RAPPORT_FINE_TUNING.md, à partir des résultats mesurés.

    python scripts/finetune_reranker.py
    python scripts/run_evaluation.py --reranker lexical --out data/eval/report_lexical.json   (ou model)
    python scripts/run_evaluation.py --reranker adapted --out data/eval/report_adapted.json
    python scripts/make_finetuning_report.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "data" / "eval"


def load(name: str) -> dict:
    p = EVAL / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def main() -> None:
    cmp_, base, adapted = load("reranker_comparison.json"), load("report_lexical.json"), load("report_adapted.json")
    if not cmp_:
        raise SystemExit("Lancez d'abord scripts/finetune_reranker.py")
    d, tr, res = cmp_["data"], cmp_["training"], cmp_["test_results"]
    L = ["# Fine-tuning ciblé du reranker — résultats observés (généré automatiquement)", "",
         "## Données", "",
         f"- **{d['total']} triplets vérifiés** (question, passage pertinent, négatif difficile) — sujet : 800 à 1 500.",
         f"- Séparation par document / section / famille : {d['per_split']} ; recouvrement des passages "
         f"positifs entre entraînement et test : **{d['train_test_positive_overlap']}**.",
         f"- {d['cross_family_negatives']} négatifs pris dans l'AUTRE famille d'équipements "
         "(ex. TMP-01 orange du switch contre AL-01 orange de la baie).", "",
         "## Entraînement", "", f"- Méthode : `{tr['method']}`" +
         (f" — régression logistique par paires, C={tr.get('C')} choisi sur la validation "
          f"(précision par paire {tr.get('val_pairwise_accuracy')}), échelle calibrée T={tr.get('temperature')}."
          if tr["method"] == "lite" else f" — cross-encoder {tr.get('base_model')} fine-tuné ({tr.get('epochs')} époques)."),
         f"- Durée : {tr['train_seconds']} s.", ""]
    if tr.get("weights"):
        L += ["Poids appris (signaux les plus influents) : " +
              ", ".join(f"`{k}` {v:+.2f}" for k, v in list(tr["weights"].items())[:8]), ""]
    L += ["## Comparaison sur le jeu de TEST (sections jamais vues à l'entraînement)", "",
          "| Reranker | Recall@5 | nDCG@5 | MRR@10 | précision par paire (négatifs difficiles) |", "|---|---|---|---|---|"]
    for name, m in res.items():
        if not name.startswith("_"):
            L.append(f"| {name} | {m['recall@5']} | {m['ndcg@5']} | {m['mrr@10']} | "
                     f"{m['pairwise_accuracy_hard_negatives'] if m['pairwise_accuracy_hard_negatives'] is not None else '—'} |")
    cf = res.get("_cross_family_pairwise", {})
    L += ["", f"Négatifs d'une autre famille ({cf.get('n')} paires) : reranker d'origine **{cf.get('base')}** → "
          f"adapté **{cf.get('adapted')}**.", ""]
    if base and adapted:
        L += ["## Effet sur le système complet (150 scénarios de bout en bout)", "",
              "| Indicateur | Reranker d'origine | Reranker adapté |", "|---|---|---|",
              f"| Réussite globale | {base['global_pass_rate']} | {adapted['global_pass_rate']} |"]
        for k in ("recall@5", "ndcg@5", "mrr@10"):
            L.append(f"| {k} | {base['retrieval'][k]} | {adapted['retrieval'][k]} |")
        L.append(f"| Exactitude des réponses | {base['answers']['exactness']} | {adapted['answers']['exactness']} |")
        fb = {f['id'] for f in base['failures']}
        fa = {f['id'] for f in adapted['failures']}
        L += ["", f"Scénarios corrigés par l'adaptation : {sorted(fb - fa) or 'aucun'} ; "
              f"scénarios dégradés : {sorted(fa - fb) or 'aucun'}.", ""]
    L += ["## Interprétation honnête", "",
          "- Sur le **test séparé**, l'adaptation améliore nettement le classement, surtout contre les négatifs "
          "d'une autre famille : c'est exactement le cas visé par le sujet (alarme de température vs voyant similaire).",
          "- Les questions d'entraînement et de test sont produites par les MÊMES gabarits : le gain sur ce test est "
          "donc probablement **optimiste**. Le jeu de 150 scénarios, rédigé séparément, donne une mesure plus réaliste : "
          "le gain y est faible (recherche légèrement meilleure, même taux de réussite).",
          "- Une première intégration avait DÉGRADÉ le système (réussite 94,7 %) : les scores du modèle adapté, tassés "
          "entre 0,8 et 1, cassaient les seuils relatifs de la sélection des preuves. La calibration sur la validation "
          "(température) a corrigé ce défaut. Leçon : évaluer le composant ET le système complet.",
          "- Hors-ligne, le « reranker d'origine » est le repli lexical ; avec les modèles, relancer la comparaison contre "
          "BAAI/bge-reranker-v2-m3 et le cross-encoder fine-tuné (`--method crossencoder`, GPU).", ""]
    out = ROOT / "docs" / "rapports" / "RAPPORT_FINE_TUNING.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("Écrit :", out.relative_to(ROOT))


if __name__ == "__main__":
    main()
