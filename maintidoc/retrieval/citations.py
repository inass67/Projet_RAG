"""Validation des citations (Étape 2).

Une citation est VALIDE si :
  1. l'étiquette [S#] correspond à une source réellement fournie au modèle (sinon : inventée) ;
  2. la source SOUTIENT la phrase qui la cite (sujet : « Une référence valide doit également
     soutenir l'affirmation associée »). Vérification sans modèle, explicable :
       - tout code technique de la phrase (AL-01, B03, INC-117...) doit apparaître dans la source ;
       - au moins 25 % des mots porteurs de sens de la phrase doivent apparaître dans la source.
Le rapport donne aussi les phrases factuelles SANS citation et un taux de soutien global.
L'agent (étape 3) peut compléter par une vérification par le modèle (prompts/evidence_check_v1.yaml).
"""
from __future__ import annotations

import re
from typing import Optional

from ..schemas import Citation, CitationCheck, CitationReport, SearchHit
from .text_utils import codes, content_words

TAG_RE = re.compile(r"\[([SH])(\d+)\]")  # S = source documentaire, H = historique MCP
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+|\n+")
NON_FACTUAL_RE = re.compile(r"^(je |nous |pouvez|merci|bonjour|voici|en résumé|note|passages pertinents|sources détaillées|attention\s*:?$)|:\s*$",
                            re.IGNORECASE)
MIN_OVERLAP = 0.25


def split_sentences(text: str) -> list[str]:
    parts = [p.strip(" -•*\t") for p in SENTENCE_RE.split(text or "")]
    return [p for p in parts if len(p) > 3]


def claims(text: str) -> list[tuple[str, list[str]]]:
    """Découpe en affirmations. Style courant : « Phrase 1. Phrase 2 [S1]. » -> la citation couvre
    les phrases non citées qui la précèdent dans la même ligne / puce."""
    out: list[tuple[str, list[str]]] = []
    for line in (text or "").splitlines():
        pending: list[str] = []
        for sentence in split_sentences(line):
            tags = [f"{k}{n}" for k, n in TAG_RE.findall(sentence)]
            if tags:
                out.append((" ".join(pending + [sentence]), tags))
                pending = []
            else:
                pending.append(sentence)
        out += [(p, []) for p in pending]
    return out


def check_support(sentence: str, source_text: str) -> tuple[bool, str]:
    clean = TAG_RE.sub("", sentence)
    missing = codes(clean) - codes(source_text)
    if missing:
        return False, f"codes absents de la source : {', '.join(sorted(missing))}"
    words = content_words(clean)
    if not words:
        return True, "phrase sans contenu vérifiable"
    overlap = len(words & content_words(source_text)) / len(words)
    if overlap < MIN_OVERLAP:
        return False, f"recouvrement lexical faible ({overlap:.0%})"
    return True, f"recouvrement {overlap:.0%}"


def history_text(item: dict) -> str:
    return " ".join(str(v) for v in item.values() if v)


def validate_citations(answer: str, hits: list[SearchHit], history: Optional[list[dict]] = None) -> CitationReport:
    history = history or []
    report = CitationReport()
    seen: set[str] = set()
    checks, supported_count, factual = [], 0, 0
    for sentence, tags in claims(answer):
        if not tags:
            if not NON_FACTUAL_RE.match(sentence) and not sentence.endswith("?") and len(content_words(sentence)) >= 3:
                report.uncited_sentences.append(sentence)
            continue
        factual += 1
        texts = []
        for tag in tags:
            idx = int(tag[1:]) - 1
            pool = hits if tag[0] == "S" else history
            if not 0 <= idx < len(pool):
                if tag not in report.invalid_tags:
                    report.invalid_tags.append(tag)
                continue
            if tag[0] == "S":
                e = hits[idx].element
                texts.append(f"{e.document_id} {e.label or ''} {e.text}")  # citer le document par son nom est permis
                citation = Citation(source_tag=tag, document_id=e.document_id, page=e.page,
                                    element_id=e.element_id, label=e.label)
            else:
                item = history[idx]
                texts.append(history_text(item))
                citation = Citation(source_tag=tag, document_id="MCP:get_equipment_history", page=0,
                                    element_id=str(item.get("ticket_id")), label=str(item.get("ticket_id")))
            if tag not in seen:
                seen.add(tag)
                report.valid.append(citation)
        valid_sources = texts
        # la phrase est soutenue si l'ensemble de ses sources valides la soutient
        combined = " ".join(texts)
        ok, reason = check_support(sentence, combined) if valid_sources else (False, "aucune source valide")
        checks.append(CitationCheck(sentence=sentence, tags=tags, supported=ok, reason=reason))
        supported_count += ok
    report.unsupported = [c for c in checks if not c.supported]
    total = factual + len(report.uncited_sentences)
    report.support_rate = round(supported_count / total, 3) if total else 0.0
    return report
