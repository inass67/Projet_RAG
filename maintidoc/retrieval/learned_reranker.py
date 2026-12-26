"""Reranker ADAPTÉ (Étape 6 — fine-tuning ciblé, sujet §5).

Deux variantes, entraînées sur les MÊMES triplets (question, positif, négatif difficile) :

  1. AdaptedCrossEncoder : fine-tuning de BAAI/bge-reranker-v2-m3 (cross-encoder multilingue) avec
     sentence-transformers — variante de référence, à lancer sur GPU (scripts/finetune_reranker.py --method crossencoder).
  2. LearnedFeatureReranker : variante légère (CPU, quelques secondes) — régression logistique PAR PAIRES
     (pos − neg) sur des signaux explicables. Elle sert quand le GPU n'est pas disponible et rend l'expérience
     reproductible partout. Les poids appris sont lisibles (quel signal compte le plus).

Signaux de la variante légère (features) :
  lexical, a priori RRF, codes communs, identifiant exact, recouvrement de mots, CLÉ de l'élément
  (1re cellule d'une ligne, libellé, titre) présente dans la question, recouvrement uniquement par des mots
  génériques (« signifie », « quel »...), famille d'équipement cohérente, couleur de voyant cohérente, type
  d'élément, renvoi d'index, longueur.
"""
from __future__ import annotations

import json
import math
import pickle
import re
from pathlib import Path
from typing import Optional, Sequence

import numpy as np

from ..schemas import Element
from .reranker import LexicalReranker
from .text_utils import codes, content_words, normalize

GENERIC = {"signifi", "signif", "quel", "quelle", "sens", "veut", "dire", "faire", "code", "alarme", "voyant",
           "indique", "correspond", "definition", "verifier", "procedure", "schema", "manuel"}
SWITCH_WORDS = re.compile(r"\b(switch|sw-fc|tmp-|psu|fan\d?|prt-|ventil|alimentation|chassis)", re.I)
SAN_WORDS = re.compile(r"\b(baie|san-lab|lun|disque|controleur|contr[ôo]leur|al-\d|volume|enceinte|hba|fabric)", re.I)
COLORS = ("orange", "rouge", "vert")
TYPES = ("text", "table", "table_row", "figure")
FEATURES = ["lexical", "prior", "code_overlap", "exact_label", "word_overlap", "key_in_question", "generic_only",
            "family_match", "family_mismatch", "color_match", "color_mismatch", *[f"type_{t}" for t in TYPES],
            "is_index", "log_len"]


def element_key(e: Element) -> str:
    """Ce dont l'élément PARLE : 1re cellule d'une ligne de tableau, sinon libellé / sous-section."""
    if e.element_type == "table_row" and e.table_rows and len(e.table_rows) > 1:
        return e.table_rows[1][0]
    return e.label if e.label and not e.label.startswith(("TAB-", "Section")) else (e.subsection or "")


def features(query: str, e: Element, prior: float, lexical: float) -> list[float]:
    qn, tn = normalize(query), normalize(f"{e.label or ''} {e.text}")
    qw, tw = content_words(query), content_words(f"{e.label or ''} {e.text}")
    qc, tc = codes(query), codes(f"{e.label or ''} {e.text}")
    common = qw & tw
    key = normalize(element_key(e))
    key_words = content_words(key)
    q_switch, q_san = bool(SWITCH_WORDS.search(qn)), bool(SAN_WORDS.search(qn))
    fam_switch = e.equipment_type == "SWITCH-FC"
    q_colors = {c for c in COLORS if c in qn}
    t_colors = {c for c in COLORS if c in tn}
    return [
        lexical, prior,
        len(qc & tc) / len(qc) if qc else 0.0,
        1.0 if e.label and e.label.upper() in qc else 0.0,
        len(common) / len(qw) if qw else 0.0,
        1.0 if key and (key in qn or (key_words and key_words <= qw)) else 0.0,
        1.0 if common and not (common - GENERIC) else 0.0,
        1.0 if (q_switch and fam_switch) or (q_san and not fam_switch) else 0.0,
        1.0 if (q_switch and not q_san and not fam_switch) or (q_san and not q_switch and fam_switch) else 0.0,
        1.0 if q_colors and q_colors & t_colors else 0.0,
        1.0 if q_colors and t_colors and not q_colors & t_colors else 0.0,
        *[1.0 if e.element_type == t else 0.0 for t in TYPES],
        1.0 if e.role == "index" else 0.0,
        math.log1p(len(e.text)) / 8.0,
    ]


class LearnedFeatureReranker:
    def __init__(self, weights: np.ndarray, bias: float = 0.0, meta: Optional[dict] = None) -> None:
        self.w, self.b = np.asarray(weights, dtype=float), float(bias)
        self.meta = meta or {}
        self.name = f"adapted-feature-reranker-{self.meta.get('version', 'v1')}"
        self._lex = LexicalReranker()

    def score(self, query: str, elements: Sequence[Element], prior: Optional[Sequence[float]] = None) -> list[float]:
        if not elements:
            return []
        if prior is None:
            prior = [1.0 - i / len(elements) for i in range(len(elements))]
        p_max = max(prior) or 1.0
        lex = self._lex.score(query, elements, prior)
        X = np.array([features(query, e, p / p_max, l) for e, p, l in zip(elements, prior, lex)])
        z = X @ self.w + self.b
        T = self.meta.get("temperature")
        if T:  # scores RELATIFS calibrés : le meilleur = 1, un négatif difficile typique ≈ 0,35 (seuil de sélection)
            zmax = float(z.max())
            return [float(math.exp((v - zmax) / T)) for v in z]
        return [float(1 / (1 + math.exp(-v))) for v in z]

    def calibrate(self, val: list[dict], elements: dict[str, Element], target: float = 0.35) -> float:
        """Calibre l'échelle des scores sur la VALIDATION : la sélection des preuves (étape 2) utilise des seuils
        relatifs (35 % du meilleur) réglés pour le reranker lexical ; sans calibration, des scores tassés entre
        0,8 et 1 font écarter la bonne ligne. T = marge médiane (pos − neg) / ln(1/target)."""
        margins = []
        for t in val:
            pos, neg = elements[t["positive_id"]], elements[t["negative_id"]]
            lp, ln_ = self._lex.score(t["question"], [pos, neg], [1.0, 1.0])
            zp = float(np.array(features(t["question"], pos, 0.5, lp)) @ self.w)
            zn = float(np.array(features(t["question"], neg, 0.5, ln_)) @ self.w)
            if zp > zn:
                margins.append(zp - zn)
        T = float(np.median(margins)) / math.log(1 / target) if margins else 1.0
        self.meta["temperature"] = round(T, 4)
        return T

    def explain(self) -> dict[str, float]:
        return {f: round(float(w), 3) for f, w in sorted(zip(FEATURES, self.w), key=lambda x: -abs(x[1]))}

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump({"w": self.w.tolist(), "b": self.b, "meta": self.meta, "features": FEATURES}, f)

    @classmethod
    def load(cls, path: Path) -> "LearnedFeatureReranker":
        with open(path, "rb") as f:
            d = pickle.load(f)
        if d.get("features") != FEATURES:
            raise ValueError("Reranker adapté incompatible avec la version des features : ré-entraînez-le")
        return cls(np.array(d["w"]), d["b"], d["meta"])


def train_feature_reranker(train: list[dict], elements: dict[str, Element], C: float = 1.0,
                           version: str = "v1") -> LearnedFeatureReranker:
    """Régression logistique par paires : on apprend w tel que w·f(pos) > w·f(neg)."""
    from sklearn.linear_model import LogisticRegression

    lex = LexicalReranker()
    X, y = [], []
    for t in train:
        pos, neg = elements[t["positive_id"]], elements[t["negative_id"]]
        lp, ln = lex.score(t["question"], [pos, neg], [1.0, 1.0])
        # a priori neutre (0,5) : on ne laisse pas le modèle apprendre « le premier est le bon »
        d = np.array(features(t["question"], pos, 0.5, lp)) - np.array(features(t["question"], neg, 0.5, ln))
        X += [d, -d]
        y += [1, 0]
    clf = LogisticRegression(C=C, fit_intercept=False, max_iter=2000)
    clf.fit(np.array(X), np.array(y))
    return LearnedFeatureReranker(clf.coef_[0], 0.0, {"version": version, "n_pairs": len(train), "C": C})


class AdaptedCrossEncoder:
    """Cross-encoder fine-tuné (dossier produit par scripts/finetune_reranker.py --method crossencoder)."""

    def __init__(self, model_dir: Path) -> None:
        from .reranker import CrossEncoderReranker

        self._inner = CrossEncoderReranker(str(model_dir))
        meta = Path(model_dir) / "maintidoc_meta.json"
        self.meta = json.loads(meta.read_text()) if meta.exists() else {}
        self.name = f"adapted-{self.meta.get('base_model', 'cross-encoder')}"

    def score(self, query: str, elements: Sequence[Element], prior: Optional[Sequence[float]] = None) -> list[float]:
        return self._inner.score(query, elements, prior)
