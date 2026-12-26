"""Outils de traitement du texte partagés : normalisation, jetons, codes techniques."""
from __future__ import annotations

import re
import unicodedata

# Codes métier (AL-01, FIG-02, INC-117, DIAG-FC-01) + identifiants de composants (B03, HBA1, VOL-DB).
CODE_RE = re.compile(r"\b(?:[A-Z]{2,6}-){1,2}\d{2,3}\b|\b[A-Z]{1,4}\d{1,3}\b|\bVOL-[A-Z0-9]+\b")
TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

STOPWORDS = set("""
a au aux avec ce ces cet cette d de des du elle en est et eux il ils je la le les leur lui ma mais me meme mes moi
mon ne nos notre nous on ou par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un une vos votre vous
y l s n c j t m quel quelle quels quelles quoi comment est-ce faut il-y dont sont etre avoir fait peut
""".split())


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def normalize(text: str) -> str:
    return strip_accents(text or "").lower().replace("’", "'")


def _stem(tok: str) -> str:
    """Racinisation très légère (pluriels, féminins) : « disques » -> « disque »."""
    if any(c.isdigit() for c in tok) or "-" in tok or len(tok) <= 4:
        return tok
    for suf in ("ification", "ifier", "ifie", "ements", "ement", "ations", "ation", "es", "s", "e"):
        if tok.endswith(suf) and len(tok) - len(suf) >= 4:
            return tok[: -len(suf)]
    return tok


def tokens(text: str) -> list[str]:
    out = []
    for tok in TOKEN_RE.findall(normalize(text)):
        if tok in STOPWORDS:
            continue
        out.append(_stem(tok))
        if "-" in tok:  # « al-04 » est aussi cherchable par « al04 »
            out.append(tok.replace("-", ""))
    return out


def codes(text: str) -> set[str]:
    return set(CODE_RE.findall(strip_accents(text or "").upper()))


def content_words(text: str) -> set[str]:
    return {t for t in tokens(text) if len(t) > 2}
