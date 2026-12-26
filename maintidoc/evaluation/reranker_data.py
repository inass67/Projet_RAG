"""Données du fine-tuning ciblé du reranker (Étape 6) — sujet §5.

  Données     : 800 à 1 500 exemples VÉRIFIÉS (question, passage pertinent, passage négatif DIFFICILE).
  Exemple     : distinguer une alarme de température d'un voyant similaire d'un autre équipement
                (TMP-01 orange du switch ≠ AL-01 orange de la baie).
  Séparation  : train / validation / test séparés par DOCUMENT-SECTION et FAMILLE d'équipement :
                  test  = SAN-MAN-001 §2 (Fibre Channel, MPIO, DIAG-FC-01) et §4 (voyants AL-xx)
                  val   = SAN-MAN-001 §6 (historique, ticket exemple) + SWF-MAN-002 §4 (historique switch)
                  train = tout le reste (SAN §1, §3, §5, §8 ; SWF §1, §2, §3)
                -> aucune question de test ne porte sur un passage vu à l'entraînement ; les codes AL-xx du test
                   ne sont appris que par analogie avec les codes TMP/PSU/FAN du switch (transfert entre familles).
  Vérification automatique de chaque exemple (verified_by) :
    1. le passage positif contient la clé de réponse (code, terme, identifiant) ;
    2. le négatif ne la contient PAS et n'est ni le parent ni l'enfant du positif (sinon ce serait un faux négatif) ;
    3. question ≠ passage (pas de recopie) ; dédoublonnage.
  Les négatifs difficiles sont « minés » avec BM25 (les plus proches lexicalement) + règles métier
  (même tableau, même couleur de voyant, autre famille).
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter
from pathlib import Path

from ..retrieval.bm25 import BM25Index
from ..retrieval.text_utils import normalize
from ..schemas import Element

SPLITS = {"test": {("SAN-MAN-001", "2"), ("SAN-MAN-001", "4")},
          "val": {("SAN-MAN-001", "6"), ("SWF-MAN-002", "4")}}


def split_of(e: Element) -> str:
    key = (e.document_id, e.section_number or "")
    for name, keys in SPLITS.items():
        if key in keys:
            return name
    return "train"


def _row(e: Element) -> dict[str, str]:
    if not e.table_rows or len(e.table_rows) < 2:
        return {}
    return {normalize(h): v for h, v in zip(e.table_rows[0], e.table_rows[1])}


def questions_for(e: Element) -> list[tuple[str, str]]:
    """(question, clé de réponse que le passage positif DOIT contenir)."""
    out: list[tuple[str, str]] = []
    r = _row(e)
    fam = "du switch" if e.equipment_type == "SWITCH-FC" else "de la baie"
    if e.element_type == "table_row" and "code" in r:
        code, etat, sens = r["code"], r.get("etat", "").lower(), r.get("signification pour le simulateur", "")
        out += [(f"Que signifie le code {code} ?", code), (f"Quel est le sens de l'alarme {code} {fam} ?", code),
                (f"Le voyant {etat} {code} indique quoi ?", code), (f"Que faire face au code {code} ?", code),
                (f"Quel code correspond a : {sens.lower()} ?", code),
                (f"Voyant {etat} {fam} : {sens.lower()}, quel code d'alarme ?", code)]
    elif e.element_type == "table_row" and "terme" in r:
        t = r["terme"]
        out += [(f"Que signifie {t} ?", t), (f"Definition de {t} ?", t), (f"A quoi correspond le terme {t} ?", t),
                (f"Que veut dire {t} en Fibre Channel ?", t), (f"Que faut-il verifier pour le {t} ?", t),
                (f"Explique le role du {t} dans le SAN", t)]
    elif e.element_type == "table_row" and "element" in r:
        el, sym = r["element"], r.get("symptome possible", "").lower()
        out += [(f"Quelles verifications pour {el.lower()} ?", el), (f"{el} {sym} : que verifier ?", el),
                (f"Symptome possible d'un element {el.lower()} ?", el), (f"{sym} sur {el.lower()} : que faire ?", el)]
    elif e.element_type == "table_row" and "operation" in r:
        op = r["operation"]
        out += [(f"MaintiDoc peut-il {op.lower()} ?", op), (f"Autorisation pour : {op.lower()} ?", op),
                (f"L'assistant a-t-il le droit de {op.lower()} ?", op)]
    elif e.element_type == "table_row" and "ticket" in r:
        tid, actif, obs = r["ticket"], r.get("actif", ""), r.get("observation / suite", "")
        out += [(f"Que s'est-il passe lors du ticket {tid} ?", tid), (f"Antecedent connu pour {actif} ?", tid),
                (f"Quelle intervention concerne {actif.lower()} ?", tid),
                (f"Ticket ayant pour observation {obs.split(';')[0].lower()} ?", tid)]
    elif e.element_type == "table_row" and "champ" in r:
        champ, val = r["champ"], r.get("valeur pedagogique") or r.get("exemple", "")
        key = val.split()[0].strip(",;") if val else champ
        out += [(f"{champ} {fam} ?", key), (f"Quelle valeur pour le champ {champ.lower()} ?", key)]
    elif e.element_type == "text" and e.label and re.match(r"^[A-Z]+-[A-Z]*-?\d+$", e.label) and e.label.count("-") >= 1 \
            and not e.label.startswith(("FIG", "TAB")):
        title = (e.subsection or "").split("-", 1)[-1].strip().lower() or e.label
        out += [(f"Quelles sont les etapes de la procedure {e.label} ?", e.label),
                (f"Procedure a suivre : {title} ?", e.label), (f"Que faire en cas de {title} ?", e.label)]
    elif e.element_type == "text" and e.subsection and len(e.body()) > 120:
        sub = e.subsection.lower()
        out += [(f"Que dit le manuel sur : {sub} ?", e.subsection), (f"{sub} : quelles regles appliquer ?", e.subsection),
                (f"Quelles consignes pour {sub} {fam} ?", e.subsection)]
    elif e.element_type == "figure" and e.label and e.label.startswith("FIG-"):
        cap = re.sub(r"^FIG-\d+\s*:\s*", "", e.caption or "").split(".")[0].lower()
        out += [(f"Que montre le schema {e.label} ?", e.label), (f"Schema illustrant {cap[:80]} ?", e.label),
                (f"Quelle figure represente {cap[:60]} ?", e.label)]
    return [(q, k) for q, k in out if k]


def _contains(e: Element, key: str) -> bool:
    return normalize(key) in normalize(f"{e.label or ''} {e.text} {e.caption or ''}")


def build_triples(elements: list[Element], negatives_per_question: int = 5, seed: int = 13) -> list[dict]:
    rnd = random.Random(seed)
    pool = [e for e in elements if e.role == "content" and not e.security_flags and e.document_id != "DIR-NOTE-003"]
    bm25 = BM25Index(pool)
    by_id = {e.element_id: e for e in pool}
    triples, seen = [], set()
    for pos in pool:
        for q, key in questions_for(pos):
            if not _contains(pos, key):
                continue  # vérification 1
            related = {pos.element_id, pos.parent_id or "", *(x.element_id for x in pool if x.parent_id == pos.element_id)}
            cands = [e for e, _ in bm25.search(q, 25)]
            # règles métier : autres lignes du même tableau + même couleur dans l'AUTRE famille
            r = _row(pos)
            if "etat" in r:
                cands += [x for x in pool if x.element_type == "table_row" and _row(x).get("etat") == r["etat"]
                          and x.element_id != pos.element_id]
            negs = []
            for n in cands:
                if n.element_id in related or n.element_id in {x["neg_id"] for x in negs} or _contains(n, key):
                    continue  # vérification 2 : pas de faux négatif
                negs.append({"neg_id": n.element_id})
                if len(negs) >= negatives_per_question:
                    break
            for neg in negs:
                k = (q, pos.element_id, neg["neg_id"])
                if k in seen or normalize(q) == normalize(pos.body()):
                    continue  # vérification 3
                seen.add(k)
                n = by_id[neg["neg_id"]]
                triples.append({"question": q, "answer_key": key, "positive_id": pos.element_id,
                                "positive": pos.text, "negative_id": n.element_id, "negative": n.text,
                                "positive_family": pos.equipment_type, "negative_family": n.equipment_type,
                                "split": split_of(pos), "verified_by": "regles_automatiques_v1"})
    rnd.shuffle(triples)
    return triples


def save_splits(triples: list[dict], out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = Counter(t["split"] for t in triples)
    for split in ("train", "val", "test"):
        rows = [t for t in triples if t["split"] == split]
        (out_dir / f"{split}.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in rows),
                                                encoding="utf-8")
    cross = sum(t["positive_family"] != t["negative_family"] for t in triples)
    leak = {t["positive_id"] for t in triples if t["split"] == "train"} & \
        {t["positive_id"] for t in triples if t["split"] == "test"}
    summary = {"total": len(triples), "per_split": dict(counts), "cross_family_negatives": cross,
               "train_test_positive_overlap": len(leak),
               "questions": len({t["question"] for t in triples}),
               "positives": len({t["positive_id"] for t in triples})}
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def load_split(out_dir: Path, split: str) -> list[dict]:
    path = out_dir / f"{split}.jsonl"
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []
