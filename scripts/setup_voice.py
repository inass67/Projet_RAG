"""Télécharge les modèles de voix locaux (reconnaissance + synthèse françaises) dans models/voix/ — une seule fois.

    python scripts/setup_voice.py

Environ 560 Mo depuis les publications GitHub du projet sherpa-onnx (Apache 2.0). Nécessaire seulement pour les notes
vocales et l'appel WhatsApp ; tout le reste de MaintiDoc fonctionne sans.
"""
from __future__ import annotations

import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from frontends.whatsapp.speech import STT_DIR, TTS_DIR, VAD_FILE, VOICE_DIR, voice_status  # noqa: E402

BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


def download(url: str, target: Path) -> None:
    with requests.get(url, stream=True, timeout=60) as r:
        r.raise_for_status()
        total, done, shown = int(r.headers.get("content-length") or 0), 0, -1
        with target.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                done += len(chunk)
                pct = 100 * done // total if total else 0
                if pct // 10 != shown:
                    shown = pct // 10
                    print(f"  {pct:3d} %  ({done >> 20} Mo)", flush=True)
    if total and done != total:
        raise OSError("téléchargement incomplet")


def reuse_neighbours() -> None:
    """Récupère les voix déjà téléchargées par une ancienne version dézippée à côté (…/MaintiDoc_final_vNN/MaintiDoc)."""
    if VOICE_DIR.resolve() != (ROOT / "models" / "voix").resolve():
        return
    candidates = [*ROOT.parent.glob("MaintiDoc*/models/voix"), *ROOT.parent.parent.glob("MaintiDoc*/MaintiDoc/models/voix")]
    for folder in candidates:
        if folder.resolve() == VOICE_DIR.resolve() or not all((folder / n).exists() for n in (STT_DIR, TTS_DIR, VAD_FILE)):
            continue
        print(f"Voix déjà présentes dans {folder} : copie…", flush=True)
        for name in (STT_DIR, TTS_DIR, VAD_FILE):
            target, part = VOICE_DIR / name, VOICE_DIR / f"{name}.part"
            if target.exists():
                continue
            if part.is_dir():
                shutil.rmtree(part)
            (shutil.copytree if (folder / name).is_dir() else shutil.copyfile)(folder / name, part)
            part.rename(target)
        return


def main() -> int:
    if "--si-absent" in sys.argv and voice_status()[0]:
        return 0
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        reuse_neighbours()
    except OSError as exc:
        print(f"Copie impossible ({exc.__class__.__name__}) : téléchargement.")
    if not (VOICE_DIR / VAD_FILE).exists():
        print("Détection de parole (Silero)…")
        part = VOICE_DIR / f"{VAD_FILE}.part"
        download(f"{BASE}/asr-models/{VAD_FILE}", part)
        part.rename(VOICE_DIR / VAD_FILE)
    for label, name, kind in (("Voix française (Piper)", TTS_DIR, "tts-models"),
                              ("Reconnaissance vocale (Parakeet v3, ~490 Mo)", STT_DIR, "asr-models")):
        if (VOICE_DIR / name).exists():
            continue
        print(f"{label}…")
        # extraction dans un dossier temporaire puis renommage : un arrêt en cours de route ne laisse rien d'incomplet
        with tempfile.TemporaryDirectory(dir=VOICE_DIR) as tmp:
            archive = Path(tmp) / "archive.tar.bz2"
            download(f"{BASE}/{kind}/{name}.tar.bz2", archive)
            with tarfile.open(archive, "r:bz2") as tar:
                tar.extractall(tmp, filter="data")
            (Path(tmp) / name).rename(VOICE_DIR / name)
    ok, why = voice_status()
    print("[OK] Voix prêtes." if ok else f"[ATTENTION] {why}")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, requests.RequestException) as exc:
        print(f"[ATTENTION] Voix non téléchargées ({exc.__class__.__name__}) : l'appel sera indisponible, le reste "
              "fonctionne. Relancez plus tard.")
        raise SystemExit(1) from None
