"""Meilleure sélection des preuves (Étape 2).

Après le reranking, on ne transmet pas aveuglément les 5 premiers candidats au modèle :
  1. pénalité des RENVOIS : une ligne de l'annexe « index des éléments » dit seulement
     « DIAG-FC-01 = Procedure », elle ne contient pas la procédure -> score x 0,5 ;
  2. seuil de pertinence RELATIF : on écarte ce qui est très loin du meilleur candidat ;
  3. DÉDOUBLONNAGE : une ligne de tableau ET le tableau entier = redondant
     (on garde la ligne, plus précise ; si 3 lignes du même tableau sont retenues, on garde le tableau) ;
     la légende répétée dans le texte ET la figure = on garde la figure ;
  4. MODALITÉ : si l'utilisateur envoie une photo, on garantit une place à la figure la plus pertinente ;
  5. au plus k preuves, chacune annotée (selection_note) pour l'explicabilité.
"""
from __future__ import annotations

from collections import Counter

from ..schemas import SearchHit


def select_evidence(hits: list[SearchHit], k: int, min_relative: float = 0.35, index_penalty: float = 0.5,
                    want_figure: bool = False, min_absolute: float = 0.05,
                    specific: bool = True, untrusted_penalty: float = 0.6) -> tuple[list[SearchHit], list[str]]:
    """specific=False : la question ne nomme aucun code précis (« le voyant orange ») -> une seule ligne de
    tableau serait trompeuse (plusieurs codes sont orange) : on garde alors le TABLEAU entier."""
    notes: list[str] = []
    if not hits:
        return [], ["Aucun candidat."]

    # 1. pénalité des renvois
    for h in hits:
        base = h.rerank_score if h.rerank_score is not None else h.score
        if h.element.role == "index":
            h.rerank_score = base * index_penalty
            h.selection_note = "renvoi d'index (pénalisé)"
        elif not h.element.trusted:  # Étape 5 : source non vérifiée (note de terrain) -> jamais devant le manuel
            h.rerank_score = base * untrusted_penalty
            h.selection_note = "source non vérifiée (pénalisée)"
        else:
            h.rerank_score = base
    ranked = sorted(hits, key=lambda h: -(h.rerank_score or 0.0))
    best = ranked[0].rerank_score or 0.0
    if best < min_absolute:
        return [], [f"Meilleur score de pertinence trop faible ({best:.2f}) : sources insuffisantes."]

    # 2. seuil relatif
    kept = [h for h in ranked if (h.rerank_score or 0) >= best * min_relative]
    if len(kept) < len(ranked):
        notes.append(f"{len(ranked) - len(kept)} candidat(s) écarté(s) : score < {min_relative:.0%} du meilleur.")

    # 3. dédoublonnage
    selected: list[SearchHit] = []
    seen_text: set[str] = set()
    figure_captions = {(h.element.page, (h.element.caption or "")[:60]) for h in kept if h.element.element_type == "figure"}
    for h in kept:
        e = h.element
        if e.element_type == "figure" and not e.caption and not (e.ocr_text or "").strip():
            notes.append(f"{e.element_id} : image décorative (ni légende ni texte), écartée comme preuve.")
            continue
        if e.element_type == "text" and any(e.page == p and cap and cap in e.body()[:200] for p, cap in figure_captions) \
                and len(e.body()) < 260:
            notes.append(f"{e.element_id} : simple reprise de la légende d'une figure retenue, écarté.")
            continue
        key = e.body().strip()[:300]
        if key in seen_text:
            continue
        seen_text.add(key)
        selected.append(h)

    # seules les lignes NETTEMENT pertinentes comptent (>= 60 % du meilleur score) : 1 ligne précise + 3 lignes
    # vaguement liées ne doivent pas faire remplacer la ligne exacte par le tableau entier.
    rows_per_table = Counter(h.element.parent_id for h in selected if h.element.element_type == "table_row"
                             and (h.rerank_score or 0) >= 0.6 * best)
    final: list[SearchHit] = []
    for h in selected:
        e = h.element
        table_kept = any(x.element.element_id == e.parent_id for x in selected)
        if e.element_type == "table" and rows_per_table.get(e.element_id, 0) and rows_per_table[e.element_id] < 3 \
                and specific:
            notes.append(f"Tableau {e.label} écarté : ses lignes pertinentes sont déjà retenues.")
            continue
        if e.element_type == "table_row" and table_kept and (rows_per_table.get(e.parent_id, 0) >= 3 or not specific):
            continue  # le tableau entier est retenu (question générale : on évite une ligne isolée trompeuse)
        final.append(h)

    # 4. garantir une figure si une photo est fournie
    top = final[:k]
    if want_figure and not any(h.element.element_type == "figure" for h in top):
        fig = next((h for h in final[k:] + [x for x in kept if x not in final]
                    if h.element.element_type == "figure"), None)
        if fig is not None:
            top = top[: k - 1] + [fig]
            fig.selection_note = "figure ajoutée (question avec photo)"
            notes.append(f"Figure {fig.element.label} ajoutée pour la comparaison visuelle.")

    for rank, h in enumerate(top, start=1):
        h.rank = rank
    return top, notes
