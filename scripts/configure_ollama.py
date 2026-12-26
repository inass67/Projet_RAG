"""Branche MaintiDoc sur le modèle Ollama installé sur ce PC et règle les délais pour un processeur (sans GPU).

    python scripts/configure_ollama.py                 # choisit le meilleur modèle déjà téléchargé
    python scripts/configure_ollama.py qwen3.5:4b      # impose un modèle

Étapes : 1) vérifie qu'Ollama répond ; 2) liste les modèles téléchargés et en choisit un (vision de préférence) ;
3) vérifie s'il accepte les images ; 4) écrit les réglages dans .env ; 5) fait un essai de génération chronométré.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
REQUIRED = "qwen3.8"  # modèle demandé par le sujet (État actuel : « Qwen3.8 via Ollama »)
PREFERENCE = (REQUIRED, "qwen3-vl", "qwen3.6", "qwen3.5", "qwen2.5vl", "qwen3", "qwen2.5", "gemma3", "llava", "mistral", "llama")


def env_value(key: str, default: str) -> str:
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    return os.environ.get(key, default)


def write_env(values: dict[str, str]) -> None:
    """Remplace les clés existantes de .env (la première occurrence fait foi) ou les ajoute à la fin."""
    if not ENV.exists():
        example = ROOT / ".env.example"
        ENV.write_text(example.read_text(encoding="utf-8") if example.exists() else "", encoding="utf-8")
    lines, done = ENV.read_text(encoding="utf-8").splitlines(), set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values and not line.lstrip().startswith("#"):
            if key in done:
                continue  # doublon : supprimé pour éviter toute ambiguïté
            out.append(f"{key}={values[key]}")
            done.add(key)
        else:
            out.append(line)
    missing = [k for k in values if k not in done]
    if missing:
        out += ["", "# --- Ollama sur processeur (écrit par scripts/configure_ollama.py) ---"]
        out += [f"{k}={values[k]}" for k in missing]
    ENV.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    url = env_value("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    try:
        tags = requests.get(f"{url}/api/tags", timeout=5).json().get("models", [])
    except requests.RequestException:
        print(f"[ECHEC] Ollama ne répond pas sur {url}.")
        print("  1) Installez Ollama : https://ollama.com/download (Windows)  2) Lancez l'application Ollama")
        print("  3) Téléchargez un modèle, par exemple :  ollama pull qwen3.5:4b   puis relancez cette commande.")
        return 1
    names = [m.get("name", "") for m in tags]
    if not names:
        print("[ECHEC] Ollama fonctionne mais aucun modèle n'est téléchargé. Exemple :  ollama pull qwen3.5:4b")
        return 1
    print("Modèles téléchargés :", ", ".join(names))
    wanted = sys.argv[1] if len(sys.argv) > 1 else None
    if wanted and wanted not in names and f"{wanted}:latest" not in names:
        print(f"[ECHEC] {wanted} n'est pas téléchargé. Lancez :  ollama pull {wanted}")
        return 1
    model = wanted or next((n for p in PREFERENCE for n in names if p in n.lower()), names[0])
    if REQUIRED not in model.lower():
        print(f"[ATTENTION] Le modèle du sujet ({REQUIRED}:27b) n'est pas téléchargé : modèle de secours {model}.")
        print(f"  Pour le modèle du sujet :  ollama pull {REQUIRED}:27b   (~18 Go ; GPU 24 Go ou ~32 Go de RAM conseillés)")
    try:  # mémoire de la machine : Qwen3.8 27B en Q4 occupe ~18 Go
        import psutil

        ram_gb = psutil.virtual_memory().total / 1024 ** 3
        if REQUIRED in model.lower() and ram_gb < 24:
            print(f"[ATTENTION] {ram_gb:.0f} Go de RAM : {model} risque de ne pas tenir en mémoire ou d'être très lent. "
                  f"Modèle plus léger possible :  .\\run.ps1 ollama <autre_modèle>")
    except ImportError:
        pass

    try:
        caps = requests.post(f"{url}/api/show", json={"model": model}, timeout=30).json().get("capabilities") or []
    except requests.RequestException:
        caps = []
    vision = "vision" in caps
    print(f"Modèle retenu : {model}  (images : {'oui' if vision else 'non — la photo est lue par OCR'})")

    values = {
        "OLLAMA_URL": url, "OLLAMA_MODEL": model,
        "OLLAMA_TIMEOUT_S": "600",            # une réponse peut prendre plusieurs minutes sur processeur
        "MAINTIDOC_MAX_SECONDS": "900",       # budget total d'une demande (boucles contrôlées)
        "MAINTIDOC_NUM_CTX": "4096",          # contexte réduit : moins de mémoire (PC 8 Go)
        "MAINTIDOC_MAX_OUTPUT_TOKENS": "512",
        "MAINTIDOC_MAX_IMAGES_TO_VLM": "1" if vision else "0",
    }
    write_env(values)
    print("Réglages écrits dans .env :", ", ".join(f"{k}={v}" for k, v in values.items()))

    print("Essai de génération (peut prendre 1 à 3 minutes la première fois : chargement du modèle)…")
    t0 = time.time()
    try:
        r = requests.post(f"{url}/api/chat", timeout=600, json={
            "model": model, "stream": False, "think": False, "options": {"num_ctx": 4096, "num_predict": 40},
            "messages": [{"role": "user", "content": "Réponds seulement : OK"}]})
        if r.status_code == 400 and "think" in r.text.lower():
            r = requests.post(f"{url}/api/chat", timeout=600, json={
                "model": model, "stream": False, "options": {"num_ctx": 4096, "num_predict": 40},
                "messages": [{"role": "user", "content": "Réponds seulement : OK"}]})
        r.raise_for_status()
        text = r.json().get("message", {}).get("content", "").strip()
    except requests.RequestException as exc:
        print(f"[ECHEC] Essai de génération : {exc}")
        return 1
    print(f"[OK] Le modèle répond en {time.time() - t0:.0f} s : {text[:80]!r}")
    print("Relancez l'application :  .\\run.ps1 app   (le voyant du modèle doit être vert 🟢)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
