# Fine-tuning ciblé du reranker — résultats observés (généré automatiquement)

## Données

- **1088 triplets vérifiés** (question, passage pertinent, négatif difficile) — sujet : 800 à 1 500.
- Séparation par document / section / famille : {'val': 169, 'test': 353, 'train': 566} ; recouvrement des passages positifs entre entraînement et test : **0**.
- 330 négatifs pris dans l'AUTRE famille d'équipements (ex. TMP-01 orange du switch contre AL-01 orange de la baie).

## Entraînement

- Méthode : `lite` — régression logistique par paires, C=0.1 choisi sur la validation (précision par paire 0.953), échelle calibrée T=1.9335.
- Durée : 1.4 s.

Poids appris (signaux les plus influents) : `word_overlap` +2.30, `key_in_question` +2.03, `lexical` +1.35, `family_match` +0.67, `family_mismatch` -0.67, `type_table` -0.61, `type_figure` +0.51, `generic_only` -0.35

## Comparaison sur le jeu de TEST (sections jamais vues à l'entraînement)

| Reranker | Recall@5 | nDCG@5 | MRR@10 | précision par paire (négatifs difficiles) |
|---|---|---|---|---|
| sans reranker | 0.847 | 0.562 | 0.483 | — |
| d'origine (repli lexical : bge-reranker-v2-m3 indisponible hors-ligne) | 0.875 | 0.732 | 0.699 | 0.782 |
| adapté (adapted-feature-reranker-v1) | 1.0 | 0.953 | 0.937 | 0.992 |

Négatifs d'une autre famille (83 paires) : reranker d'origine **0.747** → adapté **1.0**.

## Effet sur le système complet (150 scénarios de bout en bout)

| Indicateur | Reranker d'origine | Reranker adapté |
|---|---|---|
| Réussite globale | 0.987 | 0.987 |
| recall@5 | 0.984 | 1.0 |
| ndcg@5 | 0.758 | 0.767 |
| mrr@10 | 0.899 | 0.91 |
| Exactitude des réponses | 0.972 | 0.972 |

Scénarios corrigés par l'adaptation : ['DT03'] ; scénarios dégradés : ['DT12'].

## Interprétation honnête

- Sur le **test séparé**, l'adaptation améliore nettement le classement, surtout contre les négatifs d'une autre famille : c'est exactement le cas visé par le sujet (alarme de température vs voyant similaire).
- Les questions d'entraînement et de test sont produites par les MÊMES gabarits : le gain sur ce test est donc probablement **optimiste**. Le jeu de 150 scénarios, rédigé séparément, donne une mesure plus réaliste : le gain y est faible (recherche légèrement meilleure, même taux de réussite).
- Une première intégration avait DÉGRADÉ le système (réussite 94,7 %) : les scores du modèle adapté, tassés entre 0,8 et 1, cassaient les seuils relatifs de la sélection des preuves. La calibration sur la validation (température) a corrigé ce défaut. Leçon : évaluer le composant ET le système complet.
- Hors-ligne, le « reranker d'origine » est le repli lexical ; avec les modèles, relancer la comparaison contre BAAI/bge-reranker-v2-m3 et le cross-encoder fine-tuné (`--method crossencoder`, GPU).

