"""Schémas de données (Pydantic).

Un « élément » est la plus petite unité que l'on indexe et que l'on peut citer :
un passage de texte, un tableau, une ligne de tableau ou une figure.
Chaque élément garde sa PROVENANCE (document, révision, page, identifiant, empreinte),
ce qui permet de produire des citations vérifiables et de mettre l'index à jour.
"""
from __future__ import annotations

import hashlib
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

ElementType = Literal["text", "table", "table_row", "figure"]
# content    : contenu documentaire normal
# index      : simple renvoi (annexe « index des éléments ») : indexé mais pénalisé comme preuve
# evaluation : jeu de questions du manuel, JAMAIS indexé (évite la fuite des réponses attendues)
ElementRole = Literal["content", "index", "evaluation"]


class Element(BaseModel):
    element_id: str = Field(..., description="Identifiant unique et stable de l'élément")
    document_id: str
    revision: str
    page: int
    element_type: ElementType
    section: Optional[str] = None
    section_number: Optional[str] = None
    subsection: Optional[str] = None
    ref_ids: list[str] = Field(default_factory=list)
    label: Optional[str] = None
    text: str
    caption: Optional[str] = None
    ocr_text: Optional[str] = None
    ocr_confidence: Optional[float] = None
    from_ocr: bool = False                  # passage issu d'une page scannée (OCR pleine page)
    table_rows: Optional[list[list[str]]] = None
    parent_id: Optional[str] = None         # ligne de tableau -> identifiant du tableau
    image_path: Optional[str] = None
    bbox: Optional[list[float]] = None
    equipment_type: str = "SAN"
    access_groups: list[str] = Field(default_factory=lambda: ["maintenance"])
    source_file: str
    role: ElementRole = "content"
    content_hash: str = ""                  # empreinte du contenu : sert à la mise à jour incrémentale
    # --- Étape 5 : gouvernance (renseignés par security/acl.py et security/injection.py)
    equipment_family: Optional[str] = None  # stockage | reseau ...
    classification: Optional[str] = None    # interne | confidentiel | non_verifie
    trusted: bool = True                    # document de confiance (manuel validé) ou non (note de terrain)
    security_flags: list[str] = Field(default_factory=list)  # ex. ["prompt_injection:high", "exfiltration"]

    def compute_hash(self) -> str:
        h = hashlib.sha256()
        for part in (self.text, self.label or "", str(self.page), self.revision, ",".join(self.access_groups),
                     self.equipment_type, self.classification or "", str(self.trusted), ",".join(self.security_flags)):
            h.update(part.encode("utf-8"))
        if self.image_path:
            try:
                with open(self.image_path, "rb") as f:
                    h.update(f.read())
            except OSError:
                pass
        return h.hexdigest()[:32]

    def citation(self) -> str:
        tag = self.label or self.element_id
        return f"{self.document_id} (rév. {self.revision}) p.{self.page} — {tag}"

    def body(self) -> str:
        """Texte sans la ligne d'en-tête de contexte (section > sous-section)."""
        return self.text.split("\n", 1)[-1]


class DocumentInfo(BaseModel):
    document_id: str
    revision: str
    title: str
    source_file: str
    page_count: int
    empty_pages: list[int] = Field(default_factory=list)
    ocr_pages: list[int] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    backend: str
    file_hash: str = ""


class SearchHit(BaseModel):
    element: Element
    score: float
    rank: int
    sources: dict[str, int] = Field(default_factory=dict)  # rang dans chaque liste, ex. {"dense": 1, "bm25": 3}
    rerank_score: Optional[float] = None
    selection_note: Optional[str] = None


class Citation(BaseModel):
    source_tag: str
    document_id: str
    page: int
    element_id: str
    label: Optional[str] = None


class CitationCheck(BaseModel):
    sentence: str
    tags: list[str]
    supported: bool
    reason: str


class CitationReport(BaseModel):
    valid: list[Citation] = Field(default_factory=list)
    invalid_tags: list[str] = Field(default_factory=list)      # [S9] : source jamais fournie
    unsupported: list[CitationCheck] = Field(default_factory=list)  # source fournie mais ne soutient pas la phrase
    uncited_sentences: list[str] = Field(default_factory=list)
    support_rate: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.invalid_tags and self.support_rate >= 0.7


class Answer(BaseModel):
    question: str
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    invalid_citations: list[str] = Field(default_factory=list)
    citation_report: Optional[CitationReport] = None
    hits: list[SearchHit] = Field(default_factory=list)
    mode: Literal["llm", "extractive"] = "llm"
    model: Optional[str] = None
    prompt_version: Optional[str] = None
    warnings: list[str] = Field(default_factory=list)
    latency_s: Optional[float] = None


# --------------------------------------------------------------------------- #
# Sorties structurées de l'agent (section 7 du sujet)
# --------------------------------------------------------------------------- #
AgentStatus = Literal[
    "answered", "needs_clarification", "insufficient_sources", "awaiting_approval",
    "ticket_created", "ticket_rejected", "refused", "error",
]


class TicketDraft(BaseModel):
    equipment_id: str
    title: str
    description: str
    evidence: list[str] = Field(default_factory=list)
    component: Optional[str] = None
    alarm_code: Optional[str] = None
    status: str = "Brouillon - approbation requise"


class AgentResponse(BaseModel):
    status: AgentStatus
    answer: str = ""
    citations: list[Citation] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    clarification_question: Optional[str] = None
    proposed_action: Optional[dict[str, Any]] = None
    history: list[dict[str, Any]] = Field(default_factory=list)
    open_tickets: list[dict[str, Any]] = Field(default_factory=list)
    ticket: Optional[dict[str, Any]] = None
    thread_id: Optional[str] = None
    trace: list[str] = Field(default_factory=list)
    budgets: dict[str, Any] = Field(default_factory=dict)
    versions: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    security: dict[str, Any] = Field(default_factory=dict)  # Étape 5 : événements de sécurité de la demande
    quality: dict[str, Any] = Field(default_factory=dict)   # Étape 6 : qualité des citations (taux de soutien...)
    summary: str = ""          # même réponse en un court paragraphe (messageries, voix)
    summary_source: str = ""   # « manuel, page 5 »
    sources: list[dict[str, Any]] = Field(default_factory=list)  # preuves classées transmises au modèle (affichage)
