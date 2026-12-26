"""Client minimal pour Ollama (API REST locale), compatible images (modèles vision).

Ollama sert le modèle Qwen-VL en local : aucune donnée ne sort de la machine.
Documentation API : POST /api/chat avec {"model", "messages", "stream", "options"} ;
les images sont passées en base64 dans le champ "images" d'un message.
"""
from __future__ import annotations

import base64
import re
from typing import Optional

import requests

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


class OllamaError(RuntimeError):
    """rejected=True : le serveur répond mais refuse la requête (ex. modèle sans vision + images) ;
    le modèle reste disponible pour les requêtes suivantes."""

    def __init__(self, message: str, rejected: bool = False) -> None:
        super().__init__(message)
        self.rejected = rejected


class OllamaClient:
    def __init__(self, base_url: str, model: str, timeout_s: int = 120) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s

    def is_available(self) -> bool:
        """Vrai si le serveur répond ET si le modèle est déjà téléchargé (ollama pull)."""
        try:
            r = requests.get(f"{self.base_url}/api/tags", timeout=3)
            r.raise_for_status()
        except requests.RequestException:
            return False
        names = {m.get("name", "") for m in r.json().get("models", [])}
        return self.model in names or f"{self.model}:latest" in names

    def chat(self, system: str, user: str, images: Optional[list[bytes]] = None,
             temperature: float = 0.1, num_ctx: int = 8192, format: Optional[object] = None,
             num_predict: int = 1024) -> str:
        """format : None (texte libre), "json", ou un schéma JSON (sorties structurées d'Ollama >= 0.5)."""
        message = {"role": "user", "content": user}
        if images:
            message["images"] = [base64.b64encode(img).decode("ascii") for img in images]
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, message],
            "stream": False,
            # num_ctx : taille maximale du contexte ; num_predict : nombre maximal de tokens générés (§9)
            "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": num_predict},
        }
        if format is not None:
            payload["format"] = format
        payload["think"] = False  # modèles « à raisonnement » (Qwen 3 / 3.5) : réponse directe, bien plus rapide sur CPU
        try:
            r = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout_s)
            if getattr(r, "status_code", 200) == 400 and "think" in (r.text or "").lower():
                payload.pop("think")  # ancienne version d'Ollama ou modèle sans option « think »
                r = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=self.timeout_s)
        except requests.RequestException as exc:
            raise OllamaError(f"Appel Ollama impossible : {exc}") from exc
        if getattr(r, "status_code", 200) >= 400:
            detail = (r.text or "")[:200]
            raise OllamaError(f"Ollama a refusé la requête ({r.status_code}) : {detail}", rejected=r.status_code < 500)
        content = r.json().get("message", {}).get("content", "")
        return THINK_RE.sub("", content).strip()  # retire un éventuel raisonnement <think>
