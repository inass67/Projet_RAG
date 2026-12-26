"""Parole <-> texte, entièrement en local (sherpa-onnx) : aucun enregistrement vocal ne quitte la machine.

  - reconnaissance : NVIDIA Parakeet TDT 0.6B v3 (25 langues dont le français, ~0,3 s par phrase sur processeur) ;
  - synthèse       : voix française Piper « siwis » ;
  - VAD            : Silero (détecte quand la personne parle et quand elle a fini).
Installation des modèles (~560 Mo, une seule fois) :  python scripts/setup_voice.py
L'audio reste en mémoire et n'est jamais écrit sur le disque.
"""
from __future__ import annotations

import io
import os
import re
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent.parent
VOICE_DIR = Path(os.environ.get("MAINTIDOC_VOICE_DIR", str(ROOT / "models" / "voix")))
STT_DIR = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
TTS_DIR = "vits-piper-fr_FR-siwis-medium"
VAD_FILE = "silero_vad.onnx"
RATE = 16000        # fréquence attendue par la reconnaissance et le VAD
CALL_RATE = 48000   # fréquence Opus des appels WhatsApp

DIGITS = {"zéro": "0", "zero": "0", "un": "1", "une": "1", "deux": "2", "trois": "3", "quatre": "4", "cinq": "5",
          "six": "6", "sept": "7", "huit": "8", "neuf": "9"}
SPOKEN_DIGITS = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf"]


# --------------------------------------------------------------------------- #
# Texte dicté -> texte cherchable (les codes sont mal écrits par toute reconnaissance vocale)
# --------------------------------------------------------------------------- #
def normalize_transcript(text: str) -> str:
    """« l'alarme à L01 », « Al 01 », « A L zéro un » -> « AL-01 » ; « B zéro trois » -> « B03 »."""
    t = " ".join((text or "").split())
    digits = "|".join(DIGITS)
    # suite d'au moins deux chiffres dictés dont le premier est zéro : « zéro un » -> « 01 »
    t = re.sub(rf"\b(z[ée]ro)[\s-]+({digits})\b", lambda m: "0" + DIGITS[m[2].lower()], t, flags=re.I)
    t = re.sub(r"(?<!\d)0[\s.,]+(\d)\b", r"0\1", t)  # « L0, 1 » -> « L01 »
    # alarmes AL-00 à AL-99 : « AL 01 », « A.L.01 », « à L01 », « alarma L01 », « alarme L 01 »
    t = re.sub(r"\balarma\s*l[\s-]*(\d{2})\b", r"alarme AL-\1", t, flags=re.I)
    t = re.sub(r"\b[aà](?:\s+(?:et|est))?[\s.-]*l[\s.-]*(\d{2})\b", r"AL-\1", t, flags=re.I)
    t = re.sub(r"\b(alarmes?|alertes?|codes?)\s+[la][\s.-]*(\d{2})\b", r"\1 AL-\2", t, flags=re.I)
    # « cadalma L04 » : seules les alarmes ont un code en L0x
    t = re.sub(r"(?<![\w-])l[\s.-]?(0\d)\b", r"AL-\1", t, flags=re.I)
    t = re.sub(r"\balarm\w*\s+(?:\w{1,3}\s+)?(0\d)\b", r"alarme AL-\1", t, flags=re.I)  # « alarma les 04 »
    # « l'alarme à F01 » ; B0x reste un disque
    t = re.sub(r"\b(alarmes?)\s+(?:[aà]\s+)?(?!b)[a-z]{1,2}[\s.-]?(0\d)\b", r"\1 AL-\2", t, flags=re.I)
    # figures, incidents, composants
    t = re.sub(r"\b(?:fig|figure)[\s.-]*0?(\d)\b", r"FIG-0\1", t, flags=re.I)
    t = re.sub(r"\b(?:inc|incident|ticket)[\s.-]*(\d{3})\b", r"INC-\1", t, flags=re.I)
    t = re.sub(r"\b([bB])[\s-]*0(\d)\b", lambda m: f"B0{m[2]}", t)
    t = re.sub(r"\bfabri(?:que|c|k)[\s,-]*([ab])\b", lambda m: f"fabric {m[1].upper()}", t, flags=re.I)
    return re.sub(r"\bfabrica\b", "fabric A", t, flags=re.I)


def _spell(code: re.Match) -> str:
    """AL-01 -> « A L zéro un » ; INC-117 -> « incident 117 » ; FIG-04 -> « figure 4 »."""
    prefix, num = code[1].strip("-"), code[2]
    if prefix == "FIG":
        return f"figure {int(num)}"
    if prefix == "INC":
        return f"incident {int(num)}"
    letters = " ".join(p if len(p) > 3 else " ".join(p) for p in prefix.split("-"))
    said = " ".join(SPOKEN_DIGITS[int(d)] for d in num) if num.startswith("0") else str(int(num))
    return f"{letters} {said}"


def speakable(text: str) -> str:
    """Texte affiché -> texte agréable à écouter : sans markdown, sans balises de source, codes épelés."""
    t = re.sub(r"\[[SH]\d+\]", "", text or "")
    t = re.sub(r"[*_`#>]", "", t)
    t = re.sub(r"\b((?:[A-Z]{1,6}-?){1,2})(\d{2,3})\b", _spell, t)
    t = t.replace(" ; ", ", ").replace("…", ".")
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
def resample(samples: np.ndarray, source: int, target: int) -> np.ndarray:
    """Rééchantillonnage de qualité (libswresample) d'un signal mono float32 dans [-1, 1]."""
    import av

    x = np.asarray(samples, dtype=np.float32)
    if source == target or not len(x):
        return x
    frame = av.AudioFrame.from_ndarray(x[None, :], format="fltp", layout="mono")
    frame.sample_rate = source
    r = av.AudioResampler(format="fltp", layout="mono", rate=target)
    return np.concatenate([f.to_ndarray()[0] for f in [*r.resample(frame), *r.resample(None)]])


def decode_audio(data: bytes, max_seconds: int = 120) -> np.ndarray:
    """Note vocale (ogg/opus, mp4, wav…) -> mono 16 kHz, limitée à max_seconds."""
    import av

    out, total = [], 0
    with av.open(io.BytesIO(data)) as c:
        r = av.AudioResampler(format="fltp", layout="mono", rate=RATE)
        for frame in c.decode(audio=0):
            for f in r.resample(frame):
                out.append(f.to_ndarray()[0])
                total += f.samples
            if total > max_seconds * RATE:
                break
    return np.concatenate(out)[: max_seconds * RATE] if out else np.zeros(0, dtype=np.float32)


def encode_audio(samples: np.ndarray, rate: int, fmt: str = "ogg") -> bytes:
    """fmt « ogg » : note vocale WhatsApp (Opus mono) ; « wav » : lecture dans le navigateur du simulateur."""
    import av

    buf = io.BytesIO()
    codec, target = ("libopus", CALL_RATE) if fmt == "ogg" else ("pcm_s16le", rate)
    pcm = np.clip(resample(samples, rate, target) * 32767, -32768, 32767).astype(np.int16)
    with av.open(buf, "w", format=fmt) as c:
        stream = c.add_stream(codec, rate=target, layout="mono")
        frame = av.AudioFrame.from_ndarray(pcm[None, :], format="s16", layout="mono")
        frame.sample_rate = target
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            c.mux(packet)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Modèles
# --------------------------------------------------------------------------- #
class VoiceUnavailable(RuntimeError):
    pass


def voice_status() -> tuple[bool, str]:
    try:
        import aiortc  # noqa: F401
        import av  # noqa: F401
        import sherpa_onnx  # noqa: F401
    except ImportError as exc:
        return False, f"paquet manquant ({exc.name}) : pip install -r requirements-bots.txt"
    missing = [n for n in (STT_DIR, TTS_DIR, VAD_FILE) if not (VOICE_DIR / n).exists()]
    if missing:
        return False, "modèles de voix absents : python scripts/setup_voice.py"
    return True, "prêt"


class Speech:
    def __init__(self) -> None:
        ok, why = voice_status()
        if not ok:
            raise VoiceUnavailable(why)
        import sherpa_onnx as so

        self._so = so
        threads = max(1, min(4, (os.cpu_count() or 2) - 1))
        s, t = VOICE_DIR / STT_DIR, VOICE_DIR / TTS_DIR
        self._stt = so.OfflineRecognizer.from_transducer(
            encoder=str(s / "encoder.int8.onnx"), decoder=str(s / "decoder.int8.onnx"),
            joiner=str(s / "joiner.int8.onnx"), tokens=str(s / "tokens.txt"), model_type="nemo_transducer",
            num_threads=threads)
        self._tts = so.OfflineTts(so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(
            vits=so.OfflineTtsVitsModelConfig(model=str(t / "fr_FR-siwis-medium.onnx"), tokens=str(t / "tokens.txt"),
                                              data_dir=str(t / "espeak-ng-data")), num_threads=threads)))
        self._stt_lock, self._tts_lock = threading.Lock(), threading.Lock()

    def transcribe(self, samples: np.ndarray, rate: int = RATE) -> str:
        pad = np.zeros(rate // 3, dtype=np.float32)
        with self._stt_lock:
            stream = self._stt.create_stream()
            stream.accept_waveform(rate, np.concatenate([pad, np.asarray(samples, dtype=np.float32), pad]))
            self._stt.decode_stream(stream)
            return normalize_transcript(stream.result.text)

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        with self._tts_lock:
            audio = self._tts.generate(speakable(text), sid=0, speed=1.0)
        return np.asarray(audio.samples, dtype=np.float32), audio.sample_rate

    def new_vad(self):
        cfg = self._so.VadModelConfig()
        cfg.silero_vad.model = str(VOICE_DIR / VAD_FILE)
        cfg.silero_vad.threshold = 0.5
        cfg.silero_vad.min_silence_duration = 0.8   # fin de phrase : 0,8 s de silence
        cfg.silero_vad.min_speech_duration = 0.3
        cfg.silero_vad.max_speech_duration = 25
        cfg.sample_rate = RATE
        return self._so.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)


@lru_cache(maxsize=1)
def get_speech() -> Speech:
    """Modèles chargés une seule fois (~3 s), au démarrage du serveur ou au premier usage."""
    return Speech()
