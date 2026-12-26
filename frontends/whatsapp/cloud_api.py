"""API WhatsApp Business Cloud (Meta) : envoi de messages, médias et signalisation des appels.

Documentation : https://developers.facebook.com/documentation/business-messaging/whatsapp/calling
Secrets (jamais dans Git) : WHATSAPP_TOKEN, WHATSAPP_APP_SECRET, WHATSAPP_VERIFY_TOKEN — ou leurs variantes *_FILE.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Optional, Protocol

import requests

from frontends.common import split_text

MAX_TEXT = 4000      # limite WhatsApp : 4 096 caractères
MAX_MEDIA = 16 * 1024 * 1024


class Transport(Protocol):
    """Ce dont l'assistant a besoin pour parler à l'utilisateur. Deux réalisations : CloudApi et le simulateur."""

    def send_text(self, to: str, text: str) -> None: ...
    def send_buttons(self, to: str, text: str, buttons: list[tuple[str, str]]) -> None: ...
    def send_image(self, to: str, data: bytes, caption: str) -> None: ...
    def send_voice(self, to: str, ogg: bytes) -> None: ...
    def send_call_button(self, to: str, text: str) -> None: ...
    def mark_read(self, message_id: str) -> None: ...
    def download_media(self, media_id: str) -> bytes: ...
    def call_action(self, call_id: str, action: str, sdp: Optional[str] = None) -> None: ...
    def start_call(self, to: str, sdp: str) -> str: ...
    def ask_call_permission(self, to: str, text: str) -> None: ...
    def live(self, to: str, **event) -> None: ...


def read_env(name: str) -> str:
    """Valeur d'un secret : fichier NAME_FILE (Docker) sinon variable NAME (.env)."""
    path = os.environ.get(f"{name}_FILE", "")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return os.environ.get(name, "").strip()


def valid_signature(app_secret: str, body: bytes, header: Optional[str]) -> bool:
    """X-Hub-Signature-256 = HMAC-SHA256 du corps BRUT avec le secret de l'application Meta (temps constant)."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[7:])


class WhatsAppError(RuntimeError):
    pass


NO_CALL_PERMISSION = "138006"  # code de Meta : la personne n'a pas (encore) autorisé MaintiDoc à l'appeler


class CloudApi:
    def __init__(self, token: str, phone_number_id: str, version: str = "", base: str = "") -> None:
        self.token, self.phone_number_id = token, phone_number_id
        version = version or os.environ.get("WHATSAPP_GRAPH_VERSION", "v26.0")
        self.base = (base or os.environ.get("WHATSAPP_GRAPH_URL", "https://graph.facebook.com")).rstrip("/")
        self.root = f"{self.base}/{version}"

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    def _check(self, r: requests.Response) -> dict:
        if r.status_code >= 400:
            try:
                err = r.json().get("error", {})
                detail = f"{err.get('code', '')} {err.get('message', '')}".strip()
            except ValueError:
                detail = r.text[:200]
            raise WhatsAppError(f"WhatsApp {r.status_code} : {detail}")
        return r.json() if r.content else {}

    def _post(self, path: str, payload: dict) -> dict:
        return self._check(requests.post(f"{self.root}/{self.phone_number_id}/{path}", headers=self._headers(),
                                         json={"messaging_product": "whatsapp", **payload}, timeout=20))

    def _message(self, to: str, kind: str, content: dict) -> dict:
        return self._post("messages", {"recipient_type": "individual", "to": to, "type": kind, kind: content})

    def send_text(self, to: str, text: str) -> None:
        for part in split_text(text, MAX_TEXT):
            self._message(to, "text", {"body": part, "preview_url": False})

    def send_buttons(self, to: str, text: str, buttons: list[tuple[str, str]]) -> None:
        self._message(to, "interactive", {
            "type": "button", "body": {"text": text[:1024]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t[:20]}} for i, t in buttons[:3]]}})

    def send_call_button(self, to: str, text: str) -> None:
        """Bouton natif « Appeler » de WhatsApp (message interactif voice_call)."""
        self._message(to, "interactive", {
            "type": "voice_call", "body": {"text": text[:1024]},
            "action": {"name": "voice_call", "parameters": {"display_text": "Appeler MaintiDoc", "ttl_minutes": 60}}})

    def _upload(self, data: bytes, mime: str, name: str) -> str:
        r = requests.post(f"{self.root}/{self.phone_number_id}/media", headers=self._headers(), timeout=60,
                          data={"messaging_product": "whatsapp", "type": mime}, files={"file": (name, data, mime)})
        return self._check(r)["id"]

    def send_image(self, to: str, data: bytes, caption: str) -> None:
        self._message(to, "image", {"id": self._upload(data, "image/png", "figure.png"), "caption": caption[:1000]})

    def send_voice(self, to: str, ogg: bytes) -> None:
        self._message(to, "audio", {"id": self._upload(ogg, "audio/ogg", "reponse.ogg"), "voice": True})

    def mark_read(self, message_id: str) -> None:
        self._post("messages", {"status": "read", "message_id": message_id, "typing_indicator": {"type": "text"}})

    def download_media(self, media_id: str) -> bytes:
        info = self._check(requests.get(f"{self.root}/{media_id}", headers=self._headers(), timeout=20))
        if int(info.get("file_size") or 0) > MAX_MEDIA:
            raise WhatsAppError("Fichier trop volumineux")
        r = requests.get(info["url"], headers=self._headers(), timeout=60)
        r.raise_for_status()
        return r.content

    def call_action(self, call_id: str, action: str, sdp: Optional[str] = None) -> None:
        """Signalisation d'un appel : pre_accept | accept (avec la réponse SDP) | reject | terminate."""
        session = {"session": {"sdp_type": "answer", "sdp": sdp}} if sdp else {}
        self._post("calls", {"call_id": call_id, "action": action, **session})

    def start_call(self, to: str, sdp: str) -> str:
        """MaintiDoc appelle la personne (offre SDP). Meta exige son autorisation préalable : erreur 138006 sinon."""
        r = self._post("calls", {"to": to, "action": "connect", "session": {"sdp_type": "offer", "sdp": sdp}})
        return r["calls"][0]["id"]

    def ask_call_permission(self, to: str, text: str) -> None:
        """Demande native « Autoriser les appels ? » (possible dans les 24 h qui suivent un message de la personne)."""
        self._message(to, "interactive", {"type": "call_permission_request", "body": {"text": text[:1024]},
                                          "action": {"name": "call_permission_request"}})

    def live(self, to: str, **event) -> None:
        """Sous-titres et état de l'assistante : affichés par la page de l'assistante, sans équivalent dans WhatsApp."""

    def status(self) -> dict:
        """Diagnostic : python -m frontends.whatsapp.server --verifier"""
        def get(path: str, **params) -> dict:
            return self._check(requests.get(f"{self.root}/{path}", headers=self._headers(), params=params, timeout=20))

        return {"numéro": get(self.phone_number_id, fields="display_phone_number,verified_name"),
                "appels": get(f"{self.phone_number_id}/settings").get("calling", {"status": "DISABLED"})}

    def enable_calling(self) -> dict:
        """Active les appels sur le numéro (une seule fois) : python -m frontends.whatsapp.server --activer-appels"""
        return self._check(requests.post(f"{self.root}/{self.phone_number_id}/settings", headers=self._headers(),
                                         json={"calling": {"status": "ENABLED"}}, timeout=20))
