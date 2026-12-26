"""Bot Telegram de MaintiDoc : texte, photos, messages vocaux (réponse écrite ET parlée), validation des tickets.

    TELEGRAM.bat   ou   .\\run.ps1 telegram   ou   make telegram     première fois : enregistre le jeton, puis lance tout
    LANCER.bat                                                      ensuite : le bot démarre avec l'application
    python -m frontends.telegram_bot                                bot seul (service « telegram » de Docker Compose)

Même conversation que WhatsApp (whatsapp/assistant.py), donc mêmes contrôles : tout passe par l'API FastAPI (RBAC, quotas,
audit, contrôle documentaire) et un ticket n'est créé qu'après « Approuver » sur le contenu exact. Seul le transport change :
le PC interroge Telegram (getUpdates), sans adresse publique ni tunnel. La voix est reconnue et synthétisée sur le PC.

Connexion : lien ou QR code affiché dans l'application (code à usage unique, 5 minutes), ou /login <identifiant> <mdp>
(le message contenant le mot de passe est supprimé). Le bot ne répond que dans les conversations privées.
"""
from __future__ import annotations

import getpass
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

import requests

from frontends.common import ApiClient, split_text
from frontends.whatsapp.assistant import Assistant
from frontends.whatsapp.cloud_api import read_env

log = logging.getLogger("maintidoc.telegram")
TOKEN_RE = re.compile(r"(?<![\w-])\d{6,12}:[A-Za-z0-9_-]{30,60}(?![\w-])")
MAX_TEXT = 4000                  # limite Telegram : 4 096 caractères
MAX_CAPTION = 1000               # limite Telegram : 1 024
MAX_MEDIA = 16 * 1024 * 1024
MAX_AGE_S = 3600                 # messages envoyés pendant que le PC était éteint : au-delà, ignorés
POLL_S = 25
HELP = ("MaintiDoc, assistant documentaire de maintenance.\n\n"
        "• écrivez votre question ;\n• envoyez une photo, avec la question en légende ;\n"
        "• envoyez un message vocal : je réponds par écrit et à voix haute.\n\n"
        "Exemple : Que signifie l'alarme AL-01 ?\n"
        "Je réponds en un court paragraphe. Pour la réponse complète et toutes les sources : /details\n"
        "Autres commandes : /aide, /logout\nMaintiDoc ne pilote aucun équipement.")
LINK_HELP = ("Cette conversation n'est pas encore reliée à un compte MaintiDoc.\n\nDans l'application web : barre latérale, "
             "« Relier Telegram », puis scannez le QR code affiché (valable 5 minutes).")
VOICE_HINT = ("Un bot Telegram ne peut pas recevoir d'appel. Envoyez-moi un message vocal (maintenez le micro) : je vous "
              "réponds à voix haute.")


class TelegramError(RuntimeError):
    """Le message ne contient jamais l'adresse appelée : elle contient le jeton."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(f"Telegram {code} : {text}")
        self.code = code


class TelegramApi:
    """Bot API de Telegram, avec l'interface « Transport » attendue par l'assistant."""

    def __init__(self, token: str, base: str = "") -> None:
        root = (base or os.environ.get("TELEGRAM_API_URL") or "https://api.telegram.org").rstrip("/")
        self._methods, self._files = f"{root}/bot{token}", f"{root}/file/bot{token}"

    def call(self, method: str, files: Optional[dict] = None, timeout: float = 30, poll_s: int = 0, **data):
        if poll_s:   # interrogation longue : Telegram garde la requête ouverte jusqu'au prochain message
            data["timeout"], timeout = poll_s, poll_s + 15
        data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in data.items()}
        try:
            r = requests.post(f"{self._methods}/{method}", data=data, files=files, timeout=timeout)
            out = r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TelegramError(0, f"injoignable ({exc.__class__.__name__})") from None
        if not out.get("ok"):
            raise TelegramError(int(out.get("error_code") or r.status_code), str(out.get("description", ""))[:200])
        return out.get("result")

    def send_text(self, to: str, text: str) -> None:
        for part in split_text(text, MAX_TEXT):
            self.call("sendMessage", chat_id=to, text=part, link_preview_options={"is_disabled": True})

    def send_buttons(self, to: str, text: str, buttons: list[tuple[str, str]]) -> None:
        row = [{"text": title, "callback_data": key} for key, title in buttons]
        self.call("sendMessage", chat_id=to, text=text[:MAX_TEXT], reply_markup={"inline_keyboard": [row]})

    def send_image(self, to: str, data: bytes, caption: str) -> None:
        self.call("sendPhoto", chat_id=to, caption=caption[:MAX_CAPTION], files={"photo": ("figure.png", data)}, timeout=60)

    def send_voice(self, to: str, ogg: bytes) -> None:
        self.call("sendVoice", chat_id=to, files={"voice": ("reponse.ogg", ogg, "audio/ogg")}, timeout=60)

    def send_call_button(self, to: str, text: str) -> None:
        self.send_text(to, VOICE_HINT)

    def mark_read(self, message_id: str) -> None:
        pass

    def live(self, to: str, **event) -> None:
        pass

    def download_media(self, media_id: str) -> bytes:
        info = self.call("getFile", file_id=media_id)
        if int(info.get("file_size") or 0) > MAX_MEDIA:
            raise TelegramError(413, "fichier trop volumineux")
        try:
            r = requests.get(f"{self._files}/{info['file_path']}", timeout=60)
        except requests.RequestException as exc:
            raise TelegramError(0, f"téléchargement impossible ({exc.__class__.__name__})") from None
        if r.status_code != 200:
            raise TelegramError(r.status_code, "téléchargement impossible")
        return r.content


class TelegramAssistant(Assistant):
    bold, short = "", True
    help_text, link_help, channel, account = HELP, LINK_HELP, "telegram", "Conversation reliée"

    def callback(self, phone: str) -> None:
        self.t.send_text(phone, VOICE_HINT)

    def login(self, chat: str, args: list[str]) -> None:
        if len(args) != 2:
            self.t.send_text(chat, "Écrivez : /login identifiant mot-de-passe")
            return
        self._open(chat, lambda c: c.login(args[0], args[1]), "Connexion refusée : identifiant ou mot de passe incorrect.")


class TelegramBot:
    """Reçoit les messages par interrogation longue. Une conversation est traitée dans l'ordre, plusieurs en parallèle."""

    def __init__(self, token: str, client_factory: Callable[[], ApiClient] = ApiClient) -> None:
        self.api = TelegramApi(token)
        self.assistant = TelegramAssistant(self.api, client_factory)
        self.username = ""
        self.state = "démarrage"
        self._offset = 0
        self._stop = threading.Event()
        self._locks: dict[str, threading.Lock] = {}
        self._pool = ThreadPoolExecutor(4, thread_name_prefix="telegram")

    # ---- Réception -------------------------------------------------------------
    def connect(self) -> None:
        self.username = self.api.call("getMe")["username"]
        self.api.call("deleteWebhook")  # getUpdates est refusé tant qu'un webhook existe
        try:
            self.api.call("setMyCommands", commands=[{"command": "details", "description": "Réponse complète et sources"},
                                                     {"command": "aide", "description": "Ce que je sais faire"},
                                                     {"command": "logout", "description": "Se déconnecter"}])
        except TelegramError as exc:
            log.info("menu des commandes non enregistré : %s", exc)

    def run(self) -> None:
        """Boucle sans fin : une coupure d'Internet ou un refus temporaire ne l'arrête pas ; un jeton refusé, si."""
        while not self._stop.is_set():
            try:
                if not self.username:
                    self.connect()
                    self.state = "prêt"
                    log.info("bot Telegram prêt : @%s", self.username)
                self.poll()
                self.state = "prêt"
            except TelegramError as exc:
                if exc.code in (401, 404):
                    self.state = "jeton refusé par Telegram"
                    log.error("%s : relancez TELEGRAM.bat pour enregistrer un nouveau jeton", self.state)
                    return
                self.state = "ce bot est déjà lancé ailleurs" if exc.code == 409 else "Telegram injoignable, nouvel essai"
                log.warning("%s (%s)", self.state, exc)
                self._stop.wait(3)
            except Exception as exc:
                log.warning("réception Telegram : %s", exc.__class__.__name__)
                self._stop.wait(3)

    def poll(self, timeout: int = POLL_S) -> None:
        for update in self.api.call("getUpdates", offset=self._offset, poll_s=timeout,
                                    allowed_updates=["message", "callback_query"]) or []:
            self._offset = update["update_id"] + 1
            self._pool.submit(self._safe_handle, update)
        self.state = "prêt"

    def stop(self) -> None:
        self._stop.set()

    def _safe_handle(self, update: dict) -> None:
        try:
            self.handle(update)
        except Exception as exc:  # jamais de contenu utilisateur dans les journaux
            log.warning("message Telegram non traité : %s", exc.__class__.__name__)

    # ---- Un événement ------------------------------------------------------------
    def handle(self, update: dict) -> None:
        query = update.get("callback_query")
        message = (query or {}).get("message") if query else update.get("message")
        chat = (message or {}).get("chat") or {}
        if chat.get("type") != "private":   # dans un groupe, tout le monde profiterait du compte relié
            return
        to = str(chat["id"])
        with self._locks.setdefault(to, threading.Lock()):
            if query:
                self.api.call("answerCallbackQuery", callback_query_id=query["id"])
                self.api.call("editMessageReplyMarkup", chat_id=to, message_id=message["message_id"])
                self.assistant.handle_message({"from": to, "type": "interactive", "interactive": {
                    "button_reply": {"id": query.get("data", "")}}})
            elif time.time() - message.get("date", time.time()) < MAX_AGE_S:
                self._message(to, message)

    def _message(self, to: str, m: dict) -> None:
        text = (m.get("text") or "").strip()
        command, _, rest = text.partition(" ")
        command = command.split("@")[0].lower()
        if command == "/login":
            try:
                self.api.call("deleteMessage", chat_id=to, message_id=m["message_id"])
            except TelegramError:
                log.info("message de connexion non supprimé")
            self.assistant.login(to, rest.split())
            return
        photo, audio, image = m.get("photo"), m.get("voice") or m.get("audio"), m.get("document") or {}
        if photo:
            msg = {"type": "image", "image": {"id": photo[-1]["file_id"], "caption": m.get("caption")}}
        elif str(image.get("mime_type", "")).startswith("image/"):   # photo envoyée « comme fichier »
            msg = {"type": "image", "image": {"id": image["file_id"], "caption": m.get("caption")}}
        elif audio:
            msg = {"type": "audio", "audio": {"id": audio["file_id"]}}
        elif command == "/start":
            msg = {"type": "text", "text": {"body": f"lier {rest}" if rest else "aide"}}
        elif text:
            msg = {"type": "text", "text": {"body": text}}
        else:
            msg = {"type": "autre"}
        try:
            self.api.call("sendChatAction", chat_id=to, action="typing")
        except TelegramError:
            pass
        self.assistant.handle_message({"from": to, **msg})


# --------------------------------------------------------------------------- #
# Première fois : enregistrer le jeton de BotFather
# --------------------------------------------------------------------------- #
def clipboard() -> str:
    """Texte copié (Windows, macOS), jamais affiché."""
    cmd = ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"] if os.name == "nt" else ["pbpaste"]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=15).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def configure(read: Callable[[], str] = clipboard, minutes: float = 20, pause: float = 1.0,
              env_path: Optional[Path] = None, force: bool = False) -> int:
    """Attend que le jeton soit copié, le vérifie auprès de Telegram et l'enregistre dans .env. Rien n'est à coller."""
    from frontends.whatsapp.connect import ROOT, save_env

    current = read_env("TELEGRAM_BOT_TOKEN")
    if current and not force:
        try:
            print(f"[OK] Bot Telegram déjà enregistré : @{TelegramApi(current).call('getMe')['username']}", flush=True)
            return 0
        except TelegramError as exc:
            if exc.code not in (401, 404):
                print(f"[ATTENTION] {exc}. Le jeton enregistré est gardé.", flush=True)
                return 0
            print("[ATTENTION] Telegram refuse le jeton enregistré : il en faut un nouveau.", flush=True)
    print("\n=== Votre bot Telegram (une seule fois, 2 minutes) ===\n"
          "  1. Dans Telegram, ouvrez  https://t.me/BotFather  et touchez « Démarrer ».\n"
          "  2. Envoyez  /newbot\n"
          "  3. Envoyez un nom, par exemple :  MaintiDoc\n"
          "  4. Envoyez un identifiant libre qui finit par « bot », par exemple :  maintidoc_votrenom_bot\n"
          "  5. BotFather répond avec un jeton (des chiffres, « : », puis des lettres).\n"
          "     COPIEZ ce jeton sur CE PC (Telegram Web : https://web.telegram.org). C'est tout : ne collez rien ici.\n\n"
          "[...] J'attends que le jeton soit copié. Ne le montrez à personne et ne l'envoyez pas en capture.", flush=True)
    if read is clipboard and os.name != "nt" and not shutil.which("pbpaste"):
        read = lambda: getpass.getpass("Collez le jeton ici (rien ne s'affiche), puis Entrée : ")  # noqa: E731  (Linux)
    refused, deadline = "", time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        found = TOKEN_RE.search(read())
        if found and found[0] != refused:
            try:
                name = TelegramApi(found[0]).call("getMe")["username"]
            except TelegramError as exc:
                if exc.code in (401, 404):
                    refused = found[0]
                    print("[ERREUR] Telegram refuse ce jeton. Copiez-le de nouveau en entier.", flush=True)
                else:
                    print(f"[ATTENTION] {exc}. Vérifiez Internet, je réessaie.", flush=True)
                    time.sleep(4)
                continue
            save_env({"TELEGRAM_BOT_TOKEN": found[0]}, env_path or ROOT / ".env")
            os.environ["TELEGRAM_BOT_TOKEN"] = found[0]
            print(f"[OK] Jeton accepté et enregistré. Votre bot : https://t.me/{name}", flush=True)
            return 0
        time.sleep(pause)
    print("[ERREUR] Aucun jeton copié. Relancez TELEGRAM.bat.", flush=True)
    return 1


def main() -> int:
    from maintidoc.config import get_settings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
    get_settings()  # charge .env
    if "--configurer" in sys.argv:
        return configure(force="--nouveau" in sys.argv)
    token = read_env("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Aucun bot enregistré : lancez TELEGRAM.bat (ou make telegram).")
        return 1
    try:
        TelegramBot(token).run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
