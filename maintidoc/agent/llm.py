"""Appels au modèle vision-langage avec LangChain (prompting + validation des sorties).

Pour chaque tâche (réponse, analyse visuelle, vérification, brouillon de ticket) :
   prompt YAML versionné ──► ChatPromptTemplate (LangChain)
                         ──► Qwen-VL via Ollama, sortie JSON CONTRAINTE par le schéma Pydantic
                         ──► PydanticOutputParser (LangChain) : validation stricte
En cas de JSON invalide : 1 nouvel essai avec le message d'erreur, puis échec propre.
Chaque appel est compté (budget de 6 appels par demande, sujet §9).
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional, Type, TypeVar

import yaml
from pydantic import BaseModel, Field

from ..generation.ollama_client import OllamaClient, OllamaError

T = TypeVar("T", bound=BaseModel)


# --------------------------------------------------------------------------- #
# Schémas des sorties du modèle (volontairement « plats » : plus fiables pour un petit modèle)
# --------------------------------------------------------------------------- #
class VisualAnalysis(BaseModel):
    equipment_visible: bool = Field(description="Un équipement de stockage est-il visible ?")
    equipment_type: Optional[str] = Field(default=None, description="Type d'équipement visible, si identifiable")
    indicators: list[str] = Field(default_factory=list, description="Voyants visibles, ex. 'voyant orange allumé'")
    visible_codes: list[str] = Field(default_factory=list, description="Codes lisibles, ex. 'AL-01'")
    readable_text: str = Field(default="", description="Autres textes lisibles (plaque, étiquettes)")
    image_quality: Literal["lisible", "partiellement lisible", "illisible"] = "lisible"
    notes: str = ""


class LLMAnswer(BaseModel):
    answer: str = Field(description="Réponse en français avec citations [S#] / [H#]")
    uncertainties: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: Optional[str] = None


class EvidenceVerdict(BaseModel):
    supported_tags: list[str] = Field(default_factory=list)
    unsupported_tags: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    verdict: Literal["ok", "insuffisant", "contradictoire"] = "ok"


class LLMTicket(BaseModel):
    title: str
    description: str


class LLMUnavailable(RuntimeError):
    pass


class StructuredLLM:
    def __init__(self, client: OllamaClient, prompts_dir: Path, temperature: float = 0.1,
                 num_ctx: int = 8192, max_output_tokens: int = 1024) -> None:
        self.client = client
        self.num_ctx, self.max_output_tokens = num_ctx, max_output_tokens
        self.prompts_dir = Path(prompts_dir)
        self.temperature = temperature
        self._available: Optional[bool] = None
        self._prompts: dict[str, dict] = {}

    @property
    def model(self) -> str:
        return self.client.model

    def available(self, refresh: bool = False) -> bool:
        if self._available is None or refresh:
            self._available = self.client.is_available()
        return self._available

    def prompt(self, prompt_id: str) -> dict:
        if prompt_id not in self._prompts:
            self._prompts[prompt_id] = yaml.safe_load((self.prompts_dir / f"{prompt_id}.yaml").read_text(encoding="utf-8"))
        return self._prompts[prompt_id]

    def run(self, prompt_id: str, schema: Type[T], variables: dict, images: Optional[list[bytes]] = None,
            max_attempts: int = 2) -> tuple[T, int]:
        """Retourne (objet validé, nombre d'appels effectués)."""
        cfg = self.prompt(prompt_id)
        try:  # LangChain : ChatPromptTemplate + PydanticOutputParser
            from langchain_core.exceptions import OutputParserException
            from langchain_core.output_parsers import PydanticOutputParser
            from langchain_core.prompts import ChatPromptTemplate

            template = ChatPromptTemplate.from_messages([("system", cfg["system"]), ("human", cfg["user"])])
            parser = PydanticOutputParser(pydantic_object=schema)
            messages = template.format_messages(**variables)
            system, user = messages[0].content, messages[1].content
        except ImportError:  # repli sans LangChain : même gabarit {variable}, même validation Pydantic
            from pydantic import ValidationError as OutputParserException  # type: ignore[assignment]

            class _Parser:
                @staticmethod
                def parse(raw: str):
                    return schema.model_validate_json(raw)

            parser = _Parser()
            system, user = cfg["system"].format(**variables), cfg["user"].format(**variables)
        calls, last_error = 0, ""
        for _ in range(max_attempts):
            calls += 1
            extra = f"\n\nTa réponse précédente était invalide : {last_error}\nRéponds avec un JSON valide." if last_error else ""
            try:
                raw = self.client.chat(system, user + extra, images=images, temperature=self.temperature,
                                       format=schema.model_json_schema(), num_ctx=self.num_ctx,
                                       num_predict=self.max_output_tokens)
            except OllamaError as exc:
                if not getattr(exc, "rejected", False):  # serveur injoignable / délai dépassé : modèle indisponible
                    self._available = False
                raise LLMUnavailable(str(exc)) from exc
            try:
                return parser.parse(raw), calls
            except OutputParserException as exc:
                last_error = str(exc)[:300]
        raise ValueError(f"Sortie du modèle invalide après {calls} essais : {last_error}")
