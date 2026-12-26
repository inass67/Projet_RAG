"""Lecture bas niveau d'un PDF : lignes de texte, tableaux et images.

Le moteur principal est PyMuPDF (`import fitz`), comme demandé dans le projet.
Un moteur de secours pdfplumber produit EXACTEMENT la même structure
(RawPage) : la suite du pipeline ne dépend donc pas du moteur utilisé.

Pourquoi deux moteurs ?
  - PyMuPDF : rapide, très bon rendu des images, détection de tableaux.
  - pdfplumber : utile si PyMuPDF n'est pas installable (licence AGPL,
    environnement restreint) et pour comparer les extractions.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

BBox = tuple[float, float, float, float]  # x0, y0 (haut), x1, y1 (bas) — origine en haut à gauche


@dataclass
class RawLine:
    text: str
    bbox: BBox
    size: float   # taille de police (permet de repérer les titres)
    bold: bool


@dataclass
class RawTable:
    bbox: BBox
    rows: list[list[str]]


@dataclass
class RawImage:
    bbox: BBox
    png: bytes    # rendu PNG de la zone de l'image (garde l'image originale pour le VLM)


@dataclass
class RawPage:
    number: int   # numéro de page, à partir de 1 (comme dans le document)
    width: float
    height: float
    lines: list[RawLine] = field(default_factory=list)
    tables: list[RawTable] = field(default_factory=list)
    images: list[RawImage] = field(default_factory=list)


MIN_IMAGE_SIDE = 40.0  # ignore les icônes / puces minuscules (en points PDF)


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _merge_same_row(lines: list[RawLine], tol: float = 2.0) -> list[RawLine]:
    """Trie en ordre de lecture et fusionne les morceaux d'une même ligne visuelle."""
    lines = sorted(lines, key=lambda l: (round(l.bbox[1]), l.bbox[0]))
    merged: list[RawLine] = []
    for ln in lines:
        if merged and abs(merged[-1].bbox[1] - ln.bbox[1]) <= tol and ln.bbox[0] >= merged[-1].bbox[0]:
            prev = merged[-1]
            merged[-1] = RawLine(
                text=f"{prev.text} {ln.text}".strip(),
                bbox=(prev.bbox[0], min(prev.bbox[1], ln.bbox[1]), max(prev.bbox[2], ln.bbox[2]), max(prev.bbox[3], ln.bbox[3])),
                size=max(prev.size, ln.size),
                bold=prev.bold and ln.bold,
            )
        else:
            merged.append(ln)
    return merged


# --------------------------------------------------------------------------- #
# Moteur principal : PyMuPDF
# --------------------------------------------------------------------------- #
def _import_pymupdf():
    try:
        import pymupdf as fitz  # nom actuel du module (PyMuPDF >= 1.24)
    except ImportError:
        import fitz  # anciennes versions
    return fitz


def _cell_text(words: list, bbox) -> str:
    """Texte d'une cellule reconstruit à partir des MOTS de la page (ordre de lecture bloc > ligne > mot)."""
    if bbox is None:
        return ""
    x0, y0, x1, y1 = bbox
    inside = [w for w in words
              if x0 - 1 <= (w[0] + w[2]) / 2 <= x1 + 1 and y0 - 1 <= (w[1] + w[3]) / 2 <= y1 + 1]
    inside.sort(key=lambda w: (w[5], w[6], w[7]))
    return _clean(" ".join(w[4] for w in inside))


def _table_rows(tab, words: list) -> list[list[str]]:
    """Lignes d'un tableau PyMuPDF.

    Sur certains PDF, tab.extract() perd ou déplace les espaces (« AL01 - » au lieu de « AL-01 »,
    « Significationpourlesimulateur »). On garde la DÉTECTION des cellules de PyMuPDF, mais leur texte est
    reconstruit à partir des mots de la page, lus correctement. Repli sur extract() pour les vieilles versions."""
    rows_obj = getattr(tab, "rows", None)
    if rows_obj and all(hasattr(r, "cells") for r in rows_obj):
        return [[_cell_text(words, c) for c in r.cells] for r in rows_obj]
    return [[_clean(c) for c in row] for row in tab.extract()]


def read_with_pymupdf(pdf_path: Path, dpi: int = 150) -> list[RawPage]:
    fitz = _import_pymupdf()

    pages: list[RawPage] = []
    with fitz.open(str(pdf_path)) as doc:
        for page in doc:
            raw = RawPage(number=page.number + 1, width=page.rect.width, height=page.rect.height)

            # 1) Texte : get_text("dict") donne blocs > lignes > spans avec police et taille.
            lines: list[RawLine] = []
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") != 0:  # 0 = bloc texte, 1 = bloc image
                    continue
                for line in block["lines"]:
                    spans = [s for s in line["spans"] if s["text"].strip()]
                    if not spans:
                        continue
                    text = _clean("".join(s["text"] for s in line["spans"]))
                    size = max(s["size"] for s in spans)
                    # flag 16 = gras dans PyMuPDF ; on vérifie aussi le nom de police.
                    bold = all((s["flags"] & 16) or "bold" in s["font"].lower() for s in spans)
                    lines.append(RawLine(text, tuple(line["bbox"]), size, bold))
            raw.lines = _merge_same_row(lines)

            # 2) Tableaux (PyMuPDF >= 1.23).
            if hasattr(page, "find_tables"):
                words = page.get_text("words")  # (x0, y0, x1, y1, mot, bloc, ligne, n° de mot)
                for tab in page.find_tables().tables:
                    rows = _table_rows(tab, words)
                    rows = [r for r in rows if any(r)]
                    if rows:
                        raw.tables.append(RawTable(bbox=tuple(tab.bbox), rows=rows))

            # 3) Images : on rend la zone de chaque image (gère aussi les masques de transparence).
            seen: set[tuple[int, int, int, int]] = set()
            for img in page.get_images(full=True):
                xref = img[0]
                for rect in page.get_image_rects(xref):
                    rect = rect & page.rect  # on reste dans la page
                    key = tuple(round(v) for v in rect)
                    if rect.is_empty or rect.width < MIN_IMAGE_SIDE or rect.height < MIN_IMAGE_SIDE or key in seen:
                        continue
                    seen.add(key)
                    pix = page.get_pixmap(clip=rect, dpi=dpi)
                    raw.images.append(RawImage(bbox=tuple(rect), png=pix.tobytes("png")))
            raw.images.sort(key=lambda im: im.bbox[1])
            pages.append(raw)
    return pages


# --------------------------------------------------------------------------- #
# Moteur de secours : pdfplumber
# --------------------------------------------------------------------------- #
def read_with_pdfplumber(pdf_path: Path, dpi: int = 150) -> list[RawPage]:
    import pdfplumber

    pages: list[RawPage] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            raw = RawPage(number=page.page_number, width=float(page.width), height=float(page.height))

            lines: list[RawLine] = []
            for ln in page.extract_text_lines():
                chars = [c for c in ln["chars"] if c["text"].strip()]
                if not chars:
                    continue
                lines.append(RawLine(
                    text=_clean(ln["text"]),
                    bbox=(ln["x0"], ln["top"], ln["x1"], ln["bottom"]),
                    size=max(c["size"] for c in chars),
                    bold=all("bold" in c["fontname"].lower() for c in chars),
                ))
            raw.lines = _merge_same_row(lines)

            for tab in page.find_tables():
                rows = [[_clean(c) for c in row] for row in tab.extract()]
                rows = [r for r in rows if any(r)]
                if rows:
                    raw.tables.append(RawTable(bbox=tuple(tab.bbox), rows=rows))

            seen: set[tuple[int, int, int, int]] = set()
            for im in page.images:
                x0, y0 = max(im["x0"], 0), max(im["top"], 0)
                x1, y1 = min(im["x1"], page.width), min(im["bottom"], page.height)
                key = (round(x0), round(y0), round(x1), round(y1))
                if (x1 - x0) < MIN_IMAGE_SIDE or (y1 - y0) < MIN_IMAGE_SIDE or key in seen:
                    continue
                seen.add(key)
                pil = page.crop((x0, y0, x1, y1)).to_image(resolution=dpi).original
                buf = io.BytesIO()
                pil.save(buf, format="PNG")
                raw.images.append(RawImage(bbox=(x0, y0, x1, y1), png=buf.getvalue()))
            raw.images.sort(key=lambda im: im.bbox[1])
            pages.append(raw)
    return pages


def available_backend(preferred: str = "auto") -> str:
    """Choisit le moteur : PyMuPDF si possible, sinon pdfplumber."""
    if preferred in ("pymupdf", "auto"):
        try:
            _import_pymupdf()
            return "pymupdf"
        except ImportError:
            if preferred == "pymupdf":
                raise
    import pdfplumber  # noqa: F401
    return "pdfplumber"


def read_pdf(pdf_path: Path, backend: str = "auto", dpi: int = 150) -> tuple[list[RawPage], str]:
    name = available_backend(backend)
    reader = read_with_pymupdf if name == "pymupdf" else read_with_pdfplumber
    return reader(Path(pdf_path), dpi=dpi), name
