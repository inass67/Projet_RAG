"""Génération de la réponse sourcée.

1. On numérote les éléments retrouvés : [S1], [S2]...
2. On envoie au VLM : la question, les sources (texte) et les images (photo + figures).
3. On relit la réponse : chaque [S#] doit correspondre à une source réellement fournie.
   Une étiquette inventée est signalée (invalid_citations) : c'est la première brique
   de la « validation des citations » renforcée à l'étape 2.
Si Ollama est indisponible, on répond en MODE EXTRACTIF (passages bruts cités) :
l'outil reste utile et ne fabrique rien.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Optional

import yaml

from ..config import Settings
from ..schemas import Answer, Citation, SearchHit
from .ollama_client import OllamaClient, OllamaError

TAG_RE = re.compile(r"\[S(\d+)\]")


def load_prompt(prompts_dir: Path, version: str) -> dict:
    path = prompts_dir / f"{version}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def format_sources(hits: list[SearchHit], max_chars: int = 900) -> str:
    blocks = []
    for i, h in enumerate(hits, start=1):
        e = h.element
        text = e.text if len(e.text) <= max_chars else e.text[:max_chars] + "…"
        blocks.append(f"[S{i}] ({e.citation()}, type={e.element_type})\n{text}")
    return "\n\n".join(blocks)


def parse_citations(answer_text: str, hits: list[SearchHit]) -> tuple[list[Citation], list[str]]:
    valid, invalid, seen = [], [], set()
    for num in TAG_RE.findall(answer_text):
        tag = f"S{num}"
        if tag in seen:
            continue
        seen.add(tag)
        idx = int(num) - 1
        if 0 <= idx < len(hits):
            e = hits[idx].element
            valid.append(Citation(source_tag=tag, document_id=e.document_id, page=e.page,
                                  element_id=e.element_id, label=e.label))
        else:
            invalid.append(tag)
    return valid, invalid


class Answerer:
    def __init__(self, settings: Settings, client: Optional[OllamaClient] = None) -> None:
        self.settings = settings
        self.client = client or OllamaClient(settings.ollama_url, settings.ollama_model, settings.ollama_timeout_s)
        # Chaîne RAG simple de l'État actuel : toujours le prompt v0 (l'agent utilise answer_v1).
        self.prompt = load_prompt(settings.prompts_dir, "answer_v0")

    def _figure_images(self, hits: list[SearchHit]) -> tuple[list[bytes], list[str]]:
        images, tags = [], []
        for i, h in enumerate(hits, start=1):
            e = h.element
            if e.element_type == "figure" and e.image_path and Path(e.image_path).exists():
                images.append(Path(e.image_path).read_bytes())
                tags.append(f"S{i} = {e.label}")
            if len(images) >= self.settings.max_images_to_vlm:
                break
        return images, tags

    def build_messages(self, question: str, hits: list[SearchHit], photo: Optional[bytes]) -> tuple[str, str, list[bytes]]:
        fig_images, fig_tags = self._figure_images(hits)
        if photo:
            note = self.prompt["photo_note_with_photo"].format(figure_tags=", ".join(fig_tags) or "aucune")
        elif fig_images:
            note = self.prompt["photo_note_figures_only"].format(figure_tags=", ".join(fig_tags))
        else:
            note = self.prompt["photo_note_without_photo"]
        user = self.prompt["user"].format(question=question, photo_note=note, sources=format_sources(hits))
        images = ([photo] if photo else []) + fig_images
        return self.prompt["system"], user, images

    def extractive(self, question: str, hits: list[SearchHit], reason: str) -> Answer:
        lines = ["Mode extractif (le modèle de langage n'est pas disponible) : voici les passages les plus pertinents."]
        for i, h in enumerate(hits[:3], start=1):
            body = h.element.text.split("\n", 1)[-1]
            lines.append(f"- {body[:300]}{'…' if len(body) > 300 else ''} [S{i}]")
        text = "\n".join(lines)
        citations, invalid = parse_citations(text, hits)
        return Answer(question=question, answer=text, citations=citations, invalid_citations=invalid,
                      hits=hits, mode="extractive", model=None, prompt_version=self.prompt["id"], warnings=[reason])

    def answer(self, question: str, hits: list[SearchHit], photo: Optional[bytes] = None) -> Answer:
        start = time.perf_counter()
        if not hits:
            return Answer(question=question, hits=[], mode="extractive", prompt_version=self.prompt["id"],
                          answer="Aucune source pertinente n'a été trouvée dans les documents autorisés. "
                                 "Précisez l'équipement, le code d'alarme ou le composant concerné.",
                          warnings=["Aucune source récupérée"])
        system, user, images = self.build_messages(question, hits, photo)
        try:
            text = self.client.chat(system, user, images=images, temperature=self.settings.temperature)
        except OllamaError as exc:
            ans = self.extractive(question, hits, f"Ollama indisponible : {exc}")
            ans.latency_s = round(time.perf_counter() - start, 3)
            return ans
        citations, invalid = parse_citations(text, hits)
        warnings = []
        if not citations:
            warnings.append("La réponse ne cite aucune source : à vérifier.")
        if invalid:
            warnings.append(f"Citations inventées détectées et rejetées : {', '.join(invalid)}")
        return Answer(question=question, answer=text, citations=citations, invalid_citations=invalid, hits=hits,
                      mode="llm", model=self.client.model, prompt_version=self.prompt["id"], warnings=warnings,
                      latency_s=round(time.perf_counter() - start, 3))
