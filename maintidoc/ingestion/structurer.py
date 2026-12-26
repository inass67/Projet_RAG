"""Transforme les pages brutes (RawPage) en éléments indexables (Element).

Étapes :
  1. Identifier le document (identifiant, révision, titre).
  2. Supprimer en-têtes / pieds de page répétés (bruit pour la recherche).
  3. Repérer les titres de sections (police grande + gras) et sous-sections.
  4. Construire des PASSAGES par sous-section, découpés à la page (citations exactes).
  5. Indexer les TABLEAUX en entier ET ligne par ligne (conseil du manuel, p.9).
  6. Associer chaque FIGURE à sa légende (« FIG-04 : ... ») + OCR.
  7. Extraire les références (FIG-02, AL-01, INC-117, DIAG-FC-01...).
  8. Marquer le jeu de questions du manuel comme données d'ÉVALUATION (non indexées)
     pour éviter une fuite : sinon la recherche « trouverait » la question elle-même.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..schemas import DocumentInfo, Element
from .backends import RawImage, RawLine, RawPage, RawTable

# Références métier : FIG-01, ALARM-TAB-01, DIAG-FC-01, DISC-02, PROC-SAN-01, INC-104, AL-01...
REF_RE = re.compile(r"\b(?:[A-Z]{2,6}-){1,2}\d{2,3}\b")
DOC_ID_RE = re.compile(r"\b([A-Z]{2,6}-[A-Z]{2,6}-\d{3})\b")
REVISION_RE = re.compile(r"R[ée]vision\s*[:=]?\s*([\d.]+\d)", re.IGNORECASE)
SECTION_RE = re.compile(r"^(\d+)\.\s+(.+)$")
CAPTION_RE = re.compile(r"^(FIG-\d+)\s*[:|-]\s*(.*)$")
EVALUATION_SECTION_RE = re.compile(r"jeu de questions", re.IGNORECASE)
INDEX_SECTION_RE = re.compile(r"index des [ée]l[ée]ments", re.IGNORECASE)
SCANNED_PAGE_COVERAGE = 0.5  # une image couvrant > 50 % d'une page sans texte = page scannée


def extract_refs(text: str, exclude: set[str] | None = None) -> list[str]:
    exclude = exclude or set()
    seen: list[str] = []
    for ref in REF_RE.findall(text or ""):
        if ref not in exclude and ref not in seen:
            seen.append(ref)
    return seen


def slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")


# --------------------------------------------------------------------------- #
# Identification du document et nettoyage
# --------------------------------------------------------------------------- #
def detect_document_identity(pages: list[RawPage], fallback_id: str) -> tuple[str, str, str, list[str]]:
    warnings: list[str] = []
    all_text = "\n".join(l.text for p in pages for l in p.lines)
    ids = Counter(DOC_ID_RE.findall(all_text))
    doc_id = ids.most_common(1)[0][0] if ids else fallback_id

    first = "\n".join(l.text for l in pages[0].lines) if pages else ""
    revisions = REVISION_RE.findall(all_text)
    revision = (REVISION_RE.findall(first) or revisions or ["inconnue"])[0]
    other = sorted(set(revisions) - {revision})
    if other:
        warnings.append(
            f"Révisions contradictoires dans le document : {revision} (page de garde) vs {', '.join(other)}. "
            f"La révision de la page de garde est retenue."
        )

    # Titre = lignes de plus grande police sur la première page.
    title = doc_id
    if pages and pages[0].lines:
        max_size = max(l.size for l in pages[0].lines)
        title = " ".join(l.text for l in pages[0].lines if l.size >= max_size - 0.5)
    return doc_id, revision, title, warnings


def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", text.lower()).strip()


def find_repeated_margins(pages: list[RawPage], top: float = 0.07, bottom: float = 0.92) -> set[str]:
    """En-têtes/pieds = lignes de marge présentes sur au moins la moitié des pages."""
    counter: Counter[str] = Counter()
    for p in pages:
        keys = {_norm(l.text) for l in p.lines if l.bbox[1] < p.height * top or l.bbox[1] > p.height * bottom}
        counter.update(keys)
    threshold = max(2, len(pages) // 2)
    return {k for k, c in counter.items() if c >= threshold}


def is_real_table(table: RawTable) -> bool:
    """Écarte les « faux tableaux » : cadres décoratifs à une seule cellule ou une seule colonne."""
    return len(table.rows) >= 2 and max(len(r) for r in table.rows) >= 2


def _inside(inner: tuple, outer: tuple, tol: float = 2.0) -> bool:
    cx = (inner[0] + inner[2]) / 2
    cy = (inner[1] + inner[3]) / 2
    return outer[0] - tol <= cx <= outer[2] + tol and outer[1] - tol <= cy <= outer[3] + tol


# --------------------------------------------------------------------------- #
# Découpage en passages
# --------------------------------------------------------------------------- #
def split_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """Découpe un long texte sur les fins de phrase, avec chevauchement."""
    if len(text) <= max_chars:
        return [text]
    sentences = re.split(r"(?<=[.!?;:])\s+", text)
    chunks, current = [], ""
    for s in sentences:
        if current and len(current) + len(s) + 1 > max_chars:
            chunks.append(current.strip())
            current = current[-overlap:] if overlap else ""
        current = f"{current} {s}".strip()
    if current:
        chunks.append(current.strip())
    return chunks


@dataclass
class _Ctx:
    section: Optional[str] = None
    section_number: Optional[str] = None
    subsection: Optional[str] = None
    buffer: list[str] = field(default_factory=list)
    buffer_page: Optional[int] = None


class Structurer:
    def __init__(
        self,
        pdf_path: Path,
        figures_dir: Path,
        backend: str,
        ocr: Optional[Callable[[bytes], tuple[str, Optional[float]]]] = None,
        page_ocr: Optional[Callable[[bytes], tuple[str, Optional[float]]]] = None,
        max_chars: int = 1200,
        overlap: int = 150,
        access_groups: tuple[str, ...] = ("maintenance",),
        equipment_type: str = "SAN",
        forced_document_id: Optional[str] = None,
    ) -> None:
        self.forced_document_id = forced_document_id  # document importé : jamais l'identifiant lu dans le PDF
        self.pdf_path = Path(pdf_path)
        self.figures_dir = Path(figures_dir)
        self.backend = backend
        self.ocr = ocr
        self.page_ocr = page_ocr
        self.ocr_pages: list[int] = []
        self.max_chars = max_chars
        self.overlap = overlap
        self.access_groups = list(access_groups)
        self.equipment_type = equipment_type
        self.elements: list[Element] = []
        self._counters: Counter[str] = Counter()

    # ------------------------------------------------------------------ #
    def _new_id(self, kind: str, page: int) -> str:
        key = f"{kind}-p{page}"
        self._counters[key] += 1
        return f"{self.doc_id}_p{page:02d}_{kind}{self._counters[key]:02d}"

    def _base(self, ctx: _Ctx, page: int, kind: str = "text") -> dict:
        is_eval = bool(ctx.section and EVALUATION_SECTION_RE.search(ctx.section))
        is_index = bool(ctx.section and INDEX_SECTION_RE.search(ctx.section)) and kind in ("table", "table_row")
        return dict(
            document_id=self.doc_id,
            revision=self.revision,
            page=page,
            section=ctx.section,
            section_number=ctx.section_number,
            subsection=ctx.subsection,
            equipment_type=self.equipment_type,
            access_groups=self.access_groups,
            source_file=self.pdf_path.name,
            role="evaluation" if is_eval else ("index" if is_index else "content"),
        )

    def _context_header(self, ctx: _Ctx) -> str:
        parts = [p for p in (ctx.section, ctx.subsection) if p]
        return " > ".join(parts) if parts else "Page de garde"

    def _flush(self, ctx: _Ctx) -> None:
        if not ctx.buffer or ctx.buffer_page is None:
            ctx.buffer, ctx.buffer_page = [], None
            return
        body = " ".join(ctx.buffer).strip()
        header = self._context_header(ctx)
        for chunk in split_text(body, self.max_chars, self.overlap):
            text = f"{header}\n{chunk}"
            refs = extract_refs(text, {self.doc_id})
            self.elements.append(Element(
                element_id=self._new_id("txt", ctx.buffer_page),
                element_type="text",
                ref_ids=refs,
                label=self._label_for_passage(ctx, refs),
                text=text,
                **self._base(ctx, ctx.buffer_page),
            ))
        ctx.buffer, ctx.buffer_page = [], None

    def _label_for_passage(self, ctx: _Ctx, refs: list[str]) -> Optional[str]:
        if ctx.subsection:
            # 1) Sous-section nommée d'après une procédure (ex. « ... - PROC-SAN-01 »).
            own = extract_refs(ctx.subsection)
            if own:
                return own[0]
            # 2) Passage qui contient une procédure du catalogue (ex. « Reference de diagnostic : DIAG-FC-01 »).
            for ref in refs:
                if self.catalog.get(ref, "").lower().startswith("proc"):
                    return ref
        if ctx.section_number:
            return f"Section {ctx.section_number}"
        return None

    # ------------------------------------------------------------------ #
    def _add_table(self, ctx: _Ctx, page: RawPage, table: RawTable, page_text: str) -> None:
        rows = table.rows
        header, body = rows[0], rows[1:]
        # Label : une référence de type « Tableau » du catalogue citée sur la même page.
        label = None
        for ref in extract_refs(page_text, {self.doc_id}):
            if self.catalog.get(ref, "").lower().startswith("tableau"):
                label = ref
                break
        if label is None:
            self._counters[f"tab-label-p{page.number}"] += 1
            label = f"TAB-p{page.number}-{self._counters[f'tab-label-p{page.number}']}"

        md = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        md += ["| " + " | ".join(r) + " |" for r in body]
        table_text = f"{self._context_header(ctx)}\nTableau {label}\n" + "\n".join(md)
        base = self._base(ctx, page.number, kind="table")
        table_id = self._new_id("tab", page.number)
        self.elements.append(Element(
            element_id=table_id,
            element_type="table",
            ref_ids=extract_refs(table_text, {self.doc_id}),
            label=label,
            text=table_text,
            table_rows=rows,
            bbox=list(table.bbox),
            **base,
        ))
        # Indexation ligne par ligne : chaque ligne devient citable individuellement.
        for i, row in enumerate(body, start=1):
            pairs = "; ".join(f"{h}: {v}" for h, v in zip(header, row) if v)
            row_text = f"{self._context_header(ctx)}\nTableau {label}, ligne {i} — {pairs}"
            first_refs = extract_refs(row[0]) if row else []
            row_label = first_refs[0] if first_refs else f"{label}#L{i}"
            self.elements.append(Element(
                element_id=f"{table_id}_r{i:02d}",
                element_type="table_row",
                ref_ids=[label] + [r for r in extract_refs(row_text, {self.doc_id}) if r != label],
                label=row_label,
                text=row_text,
                table_rows=[header, row],
                parent_id=table_id,
                **base,
            ))

    def _add_figure(self, ctx: _Ctx, page: RawPage, image: RawImage, caption: Optional[str]) -> None:
        ocr_text, ocr_conf = self.ocr(image.png) if self.ocr else ("", None)
        label = None
        if caption:
            m = CAPTION_RE.match(caption)
            label = m.group(1) if m else None
        if label is None:
            fig_refs = [r for r in extract_refs(ocr_text) if r.startswith("FIG-")]
            label = fig_refs[0] if fig_refs else None
        if label is None:
            self._counters[f"img-p{page.number}"] += 1
            label = f"IMG-p{page.number}-{self._counters[f'img-p{page.number}']}"

        self.figures_dir.mkdir(parents=True, exist_ok=True)
        image_path = self.figures_dir / f"{self.doc_id}_{slug(label)}.png"
        image_path.write_bytes(image.png)

        text = (
            f"{self._context_header(ctx)}\nFigure {label}. "
            f"Légende : {caption or 'aucune légende détectée'}. "
            f"Texte lu dans l'image (OCR) : {ocr_text or 'aucun'}"
        )
        refs = [label] + [r for r in extract_refs(f"{caption or ''} {ocr_text}", {self.doc_id}) if r != label]
        self.elements.append(Element(
            element_id=self._new_id("fig", page.number),
            element_type="figure",
            ref_ids=refs,
            label=label,
            text=text,
            caption=caption,
            ocr_text=ocr_text or None,
            ocr_confidence=ocr_conf,
            image_path=str(image_path),
            bbox=list(image.bbox),
            **self._base(ctx, page.number),
        ))

    # ------------------------------------------------------------------ #
    @staticmethod
    def _is_scanned(page: RawPage) -> bool:
        area = page.width * page.height
        return any((im.bbox[2] - im.bbox[0]) * (im.bbox[3] - im.bbox[1]) > SCANNED_PAGE_COVERAGE * area
                   for im in page.images)

    def _add_scanned_page(self, ctx: _Ctx, page: RawPage) -> None:
        """Page scannée : l'OCR pleine page devient un (ou plusieurs) passage(s) de texte."""
        image = max(page.images, key=lambda im: (im.bbox[2] - im.bbox[0]) * (im.bbox[3] - im.bbox[1]))
        text, conf = self.page_ocr(image.png) if self.page_ocr else ("", None)
        if not text:
            return
        self.ocr_pages.append(page.number)
        header = self._context_header(ctx)
        for chunk in split_text(text, self.max_chars, self.overlap):
            full = f"{header}\n{chunk}"
            refs = extract_refs(full, {self.doc_id})
            self.elements.append(Element(
                element_id=self._new_id("ocr", page.number),
                element_type="text",
                ref_ids=refs,
                label=self._label_for_passage(ctx, refs),
                text=full,
                from_ocr=True,
                ocr_confidence=conf,
                **self._base(ctx, page.number),
            ))

    def _build_catalog(self, pages: list[RawPage]) -> dict[str, str]:
        """Lit la table d'index du document (« Reference | Type | Contenu ») si elle existe."""
        catalog: dict[str, str] = {}
        for p in pages:
            for t in p.tables:
                head = [h.lower() for h in t.rows[0]]
                if len(head) >= 2 and head[0].startswith("ref") and "type" in head[1]:
                    for row in t.rows[1:]:
                        for ref in extract_refs(row[0]):
                            catalog[ref] = row[1]
        return catalog

    @staticmethod
    def _find_caption(lines: list[RawLine], image: RawImage) -> Optional[tuple[str, list[int]]]:
        """Légende = ligne « FIG-xx : ... » juste sous (ou juste au-dessus de) l'image, + suite du paragraphe."""
        for idx, ln in enumerate(lines):
            below = 0 <= ln.bbox[1] - image.bbox[3] <= 40
            above = 0 <= image.bbox[1] - ln.bbox[3] <= 25
            if (below or above) and CAPTION_RE.match(ln.text):
                used, text = [idx], ln.text
                j = idx + 1
                while j < len(lines) and lines[j].bbox[1] - lines[j - 1].bbox[3] < 6 and not lines[j].bold:
                    text += " " + lines[j].text
                    used.append(j)
                    j += 1
                return text, used
        return None

    # ------------------------------------------------------------------ #
    def run(self, pages: list[RawPage]) -> tuple[DocumentInfo, list[Element]]:
        self.doc_id, self.revision, title, warnings = detect_document_identity(pages, slug(self.pdf_path.stem))
        if self.forced_document_id:
            self.doc_id = self.forced_document_id
        self.catalog = self._build_catalog(pages)
        margins = find_repeated_margins(pages)
        all_sizes = Counter(round(l.size) for p in pages for l in p.lines)
        body_size = all_sizes.most_common(1)[0][0] if all_sizes else 9
        empty_pages: list[int] = []
        ctx = _Ctx()

        for page in pages:
            page.tables = [t for t in page.tables if is_real_table(t)]
            lines = [l for l in page.lines if _norm(l.text) not in margins]
            lines = [l for l in lines if not any(_inside(l.bbox, t.bbox) for t in page.tables)]
            if not lines and not page.tables and not page.images:
                empty_pages.append(page.number)
                continue
            if not lines and not page.tables and self._is_scanned(page):
                self._add_scanned_page(ctx, page)
                continue
            page_text = " ".join(l.text for l in lines)

            # Légendes des figures (elles restent aussi dans le flux de texte).
            captions: dict[int, str] = {}
            for i, im in enumerate(page.images):
                found = self._find_caption(lines, im)
                if found:
                    captions[i] = found[0]

            # Événements de la page triés de haut en bas : lignes, tableaux, images.
            events: list[tuple[float, str, object]] = [(l.bbox[1], "line", l) for l in lines]
            events += [(t.bbox[1], "table", t) for t in page.tables]
            events += [(im.bbox[1], "image", (i, im)) for i, im in enumerate(page.images)]
            events.sort(key=lambda e: e[0])

            for _, kind, obj in events:
                if kind == "line":
                    ln: RawLine = obj  # type: ignore[assignment]
                    m = SECTION_RE.match(ln.text)
                    is_section = ln.bold and ln.size >= body_size * 1.4 and m is not None
                    is_subsection = ln.bold and not is_section and ln.size >= body_size * 1.1 and page.number > 1
                    if is_section:
                        self._flush(ctx)
                        ctx.section, ctx.section_number, ctx.subsection = ln.text, m.group(1), None
                        continue
                    if is_subsection:
                        self._flush(ctx)
                        ctx.subsection = ln.text
                        continue
                    if ctx.buffer_page is not None and ctx.buffer_page != page.number:
                        self._flush(ctx)  # une citation = une page : on coupe au changement de page
                    if ctx.buffer_page is None:
                        ctx.buffer_page = page.number
                    ctx.buffer.append(ln.text)
                elif kind == "table":
                    self._flush(ctx)
                    self._add_table(ctx, page, obj, page_text)  # type: ignore[arg-type]
                else:
                    i, im = obj  # type: ignore[misc]
                    # Une figure clôt l'encadré précédent : on ne la rattache pas à la sous-section.
                    self._flush(ctx)
                    ctx.subsection = None
                    self._add_figure(ctx, page, im, captions.get(i))
            self._flush(ctx)

        if empty_pages:
            warnings.append(f"Pages sans contenu exploitable : {empty_pages}")
        if self.ocr_pages:
            warnings.append(f"Pages scannées traitées par OCR (vérifier la qualité) : {self.ocr_pages}")
        for e in self.elements:
            e.content_hash = e.compute_hash()
        info = DocumentInfo(
            document_id=self.doc_id,
            revision=self.revision,
            title=title,
            source_file=self.pdf_path.name,
            page_count=len(pages),
            empty_pages=empty_pages,
            ocr_pages=self.ocr_pages,
            warnings=warnings,
            backend=self.backend,
        )
        return info, self.elements
