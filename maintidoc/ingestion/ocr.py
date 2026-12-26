"""OCR local (Tesseract) : figures, schémas, pages scannées et photos.

Deux usages :
  - ocr_with_confidence(png) -> (texte, confiance moyenne 0-100)
    On garde uniquement les mots dont la confiance Tesseract >= min_conf : le bruit
    produit sur une photo décorative (« taf ER: Sa ») est ainsi éliminé.
  - ocr_png(png) -> texte (raccourci).
L'OCR est optionnel : sans Tesseract, on renvoie ("", None).
"""
from __future__ import annotations

import io
import os
import re
from typing import Optional

from PIL import Image

# Tesseract lance un thread OpenMP par cœur : deux OCR simultanés (deux techniciens, API + indexation) se bloquent
# alors mutuellement pendant plusieurs minutes. Un seul thread par OCR est aussi rapide et supporte la concurrence.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")
OCR_TIMEOUT_S = float(os.environ.get("MAINTIDOC_OCR_TIMEOUT_S", "60"))

WORDLIKE_RE = re.compile(r"[A-Za-zÀ-ÿ]{4,}[.,:;]?|[A-Z]{2,}-[\w-]+|\d[\w-]*")


def _prepare(png: bytes, min_width: int = 1600) -> Image.Image:
    img = Image.open(io.BytesIO(png)).convert("L")  # niveaux de gris : OCR plus stable
    if img.width < min_width:  # agrandir aide beaucoup sur les petits libellés
        ratio = min_width / img.width
        img = img.resize((int(img.width * ratio), int(img.height * ratio)))
    return img


def ocr_with_confidence(png: bytes, lang: str = "fra+eng", min_conf: float = 55.0,
                        psm: int = 11) -> tuple[str, Optional[float]]:
    try:
        import pytesseract
    except ImportError:
        return "", None
    try:
        img = _prepare(png)
        data = pytesseract.image_to_data(img, lang=lang, config=f"--psm {psm}",
                                         output_type=pytesseract.Output.DICT, timeout=OCR_TIMEOUT_S)
    except Exception:  # binaire Tesseract absent, langue non installée ou délai dépassé
        return "", None
    words, confs = [], []
    for word, conf in zip(data.get("text", []), data.get("conf", [])):
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            continue
        word = (word or "").strip()
        if conf >= min_conf and len(word) > 1 and re.search(r"[A-Za-zÀ-ÿ0-9]", word):
            words.append(word)
            confs.append(conf)
    if not words:
        return "", None
    # Contrôle qualité global : trop peu de « vrais mots » => illustration, pas du texte.
    if sum(bool(WORDLIKE_RE.fullmatch(w)) for w in words) / len(words) < 0.4:
        return "", None
    return " ".join(words), round(sum(confs) / len(confs), 1)


def ocr_png(png: bytes, lang: str = "fra+eng") -> str:
    """OCR d'une PHOTO de terrain : deux passes fusionnées.

    psm 11 (texte épars) lit bien les étiquettes dispersées d'un schéma, mais rate souvent le texte encadré
    d'un afficheur (ex. « Code : AL-01 ») ; psm 3 (blocs) le lit. On garde l'union, sans doublons."""
    sparse = ocr_with_confidence(png, lang=lang)[0]
    block = ocr_with_confidence(png, lang=lang, psm=3)[0]
    seen, words = set(), []
    for w in f"{block} {sparse}".split():
        if w.lower() not in seen:
            seen.add(w.lower())
            words.append(w)
    return " ".join(words)


def ocr_page(png: bytes, lang: str = "fra+eng") -> tuple[str, Optional[float]]:
    """OCR d'une page scannée entière : mode « bloc de texte » (psm 3) qui garde l'ordre de lecture."""
    return ocr_with_confidence(png, lang=lang, min_conf=50.0, psm=3)
