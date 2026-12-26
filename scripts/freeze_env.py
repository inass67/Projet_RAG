"""Fige l'environnement qui FONCTIONNE sur votre machine (sujet §11.1 « Figer les dépendances, révisions de
modèles et configurations »).

Usage :  python scripts/freeze_env.py
Écrit :
  requirements.lock         versions exactes de tous les paquets installés (pip freeze)
  config/models.lock.yaml   révision (commit Hugging Face) de chaque modèle utilisé + modèle Ollama
Commitez ces deux fichiers : l'image Docker et la CI peuvent alors réinstaller exactement le même environnement :
  pip install -r requirements.lock
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from maintidoc.config import get_settings  # noqa: E402


def hf_revision(repo: str) -> str:
    try:
        from huggingface_hub import model_info

        return model_info(repo).sha or "inconnue"
    except Exception as exc:  # hors-ligne
        return f"inconnue ({exc.__class__.__name__})"


def main() -> None:
    frozen = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, text=True, check=True).stdout
    (ROOT / "requirements.lock").write_text(f"# python {sys.version.split()[0]}\n{frozen}", encoding="utf-8")
    s = get_settings()
    models = {m: hf_revision(m) for m in (s.text_model, s.clip_image_model if "/" in s.clip_image_model
                                          else f"sentence-transformers/{s.clip_image_model}",
                                          s.clip_text_model, s.reranker_model)}
    ollama = "inconnu"
    try:
        import requests

        tags = requests.get(f"{s.ollama_url}/api/tags", timeout=5).json().get("models", [])
        ollama = next((f"{m['name']}@{m.get('digest', '')[:12]}" for m in tags if m["name"].startswith(s.ollama_model)),
                      "non téléchargé")
    except Exception:
        pass
    lock = {"python": sys.version.split()[0], "huggingface_models": models, "ollama_model": ollama,
            "prompt_version": s.prompt_version, "reranker_mode": s.reranker_mode, "app_version": s.app_version}
    (ROOT / "config" / "models.lock.yaml").write_text(yaml.safe_dump(lock, allow_unicode=True, sort_keys=False),
                                                      encoding="utf-8")
    print(json.dumps(lock, ensure_ascii=False, indent=2))
    print("Écrit : requirements.lock et config/models.lock.yaml")


if __name__ == "__main__":
    main()
