"""Webhook WhatsApp de MaintiDoc et simulateur local.

    python -m frontends.whatsapp.server                     webhook + simulateur -> http://localhost:8002/simulateur
    python -m frontends.whatsapp.server --activer-appels    active les appels sur votre numéro WhatsApp Business
    python -m frontends.whatsapp.server --verifier          contrôle la configuration Meta (sans afficher les secrets)

  GET  /webhook   vérification de l'abonnement par Meta (jeton de vérification)
  POST /webhook   événements « messages » et « calls » (signature HMAC obligatoire)
  GET  /assistante  assistante avec avatar : appel vocal dans l'application web ou sur un téléphone du même Wi-Fi
  GET  /simulateur  faux téléphone dans le navigateur : MÊME code (assistant, voix, WebRTC, API), seul Meta est remplacé.
                    Désactivé en production et si WHATSAPP_SIMULATOR=false.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel

from frontends.telegram_bot import TelegramBot
from frontends.whatsapp import phone_access
from frontends.whatsapp.assistant import Assistant, Seen
from frontends.whatsapp.cloud_api import MAX_MEDIA, CloudApi, read_env, valid_signature
from frontends.whatsapp.speech import encode_audio, get_speech, voice_status
from maintidoc.config import get_settings  # charge aussi le fichier .env

settings = get_settings()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s : %(message)s")
log = logging.getLogger("maintidoc.whatsapp")
PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
PUBLIC_NUMBER = re.sub(r"\D", "", os.environ.get("WHATSAPP_NUMBER", ""))
MAX_AGE_S = 3600        # Meta peut relivrer un message pendant des jours : au-delà d'une heure, on l'ignore
MAX_CALL_AGE_S = 60     # au-delà, l'appelant a déjà raccroché
SIM_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def simulator_enabled() -> bool:
    return settings.environment != "production" and os.environ.get("WHATSAPP_SIMULATOR", "true").lower() == "true"


def telegram_enabled() -> bool:
    """Activé par LANCER.bat. Avec Docker, le bot est un service à part : deux lecteurs se gêneraient."""
    return bool(read_env("TELEGRAM_BOT_TOKEN")) and os.environ.get("TELEGRAM_AVEC_ASSISTANTE", "false").lower() == "true"


class Channel:
    """Un transport (Meta ou simulateur) + sa conversation + ses appels."""

    def __init__(self, transport, ice_servers: list[str]) -> None:
        self.transport, self.ice_servers = transport, ice_servers
        self.assistant, self.seen = Assistant(transport), Seen()
        self.calls: Any = None
        self._lock = asyncio.Lock()

    async def call_manager(self):
        async with self._lock:
            if self.calls is None:
                from frontends.whatsapp.calls import CallManager

                self.calls = CallManager(self.transport, self.assistant, await asyncio.to_thread(get_speech),
                                         self.ice_servers)
                self.assistant.on_decision = self.calls.announce_decision
            return self.calls

    async def ring(self, phone: str) -> None:
        """Fait sonner la personne : vrai appel WhatsApp, ou sonnerie sur la page de l'assistante."""
        if isinstance(self.transport, SimTransport):
            self.transport.live(phone, type="incoming")
        else:
            await (await self.call_manager()).dial(phone)

    async def dispatch(self, payload: dict, phone_number_id: str = "") -> None:
        loop = asyncio.get_running_loop()
        self.assistant.on_callback = lambda phone: asyncio.run_coroutine_threadsafe(self.ring(phone), loop)
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value") or {}
                target = (value.get("metadata") or {}).get("phone_number_id", "")
                if phone_number_id and target and target != phone_number_id:
                    continue  # événement d'un autre numéro du même compte
                for msg in value.get("messages", []):
                    if self._fresh(msg, MAX_AGE_S) and self.seen.first_time(msg["id"]):
                        await asyncio.to_thread(self.assistant.handle_message, msg)
                for call in value.get("calls", []):
                    if self.seen.first_time(f"{call['id']}:{call.get('event')}"):
                        await self._call(call)
                for s in value.get("statuses", []):
                    if s.get("type") == "call" and self.calls is not None and self.seen.first_time(
                            f"{s['id']}:{s.get('status')}"):
                        await self.calls.progress(s["id"], s.get("status", ""))

    @staticmethod
    def _fresh(item: dict, max_age: int) -> bool:
        try:
            return time.time() - float(item.get("timestamp") or time.time()) < max_age
        except ValueError:
            return False

    async def _call(self, call: dict) -> None:
        if call.get("event") == "terminate":
            if self.calls is not None:
                await self.calls.end(call["id"])
        elif call.get("direction") == "BUSINESS_INITIATED":
            if call.get("event") == "connect" and self.calls is not None:
                await self.calls.progress(call["id"], "connect", (call.get("session") or {}).get("sdp", ""))
        elif call.get("event") == "connect" and self._fresh(call, MAX_CALL_AGE_S):
            ok, why = voice_status()
            if not ok:
                log.warning("appel refusé : %s", why)
                await asyncio.to_thread(self.transport.call_action, call["id"], "reject")
                await asyncio.to_thread(self.assistant._safe_send, call["from"],
                                        "Les appels ne sont pas activés sur ce serveur. Écrivez votre question ici.")
                return
            await (await self.call_manager()).connect(call)


# --------------------------------------------------------------------------- #
# Simulateur : remplace UNIQUEMENT le réseau de Meta
# --------------------------------------------------------------------------- #
class SimTransport:
    def __init__(self) -> None:
        self.events: dict[str, list[dict]] = {}
        self.media: dict[str, bytes] = {}
        self.answers: dict[str, asyncio.Future] = {}
        self.owners: dict[str, str] = {}
        self._lock = threading.Lock()

    def _add(self, to: str, **event) -> None:
        with self._lock:
            box = self.events.setdefault(to, [])
            box.append({"n": len(box) + 1, **event})

    def _keep(self, data: bytes) -> str:
        with self._lock:
            key = secrets.token_urlsafe(16)
            self.media[key] = data
            while len(self.media) > 60:
                self.media.pop(next(iter(self.media)))
            return key

    def send_text(self, to: str, text: str) -> None:
        self._add(to, type="text", text=text)

    def send_buttons(self, to: str, text: str, buttons: list[tuple[str, str]]) -> None:
        self._add(to, type="buttons", text=text, buttons=[{"id": i, "title": t} for i, t in buttons])

    def send_call_button(self, to: str, text: str) -> None:
        self._add(to, type="call", text=text)

    def send_image(self, to: str, data: bytes, caption: str) -> None:
        self._add(to, type="image", media=self._keep(data), text=caption)

    def send_voice(self, to: str, ogg: bytes) -> None:
        self._add(to, type="audio", media=self._keep(ogg))

    def live(self, to: str, **event) -> None:
        self._add(to, **event)

    def mark_read(self, message_id: str) -> None:
        pass

    def download_media(self, media_id: str) -> bytes:
        return self.media[media_id]

    def call_action(self, call_id: str, action: str, sdp: Optional[str] = None) -> None:
        fut, to = self.answers.get(call_id), self.owners.get(call_id, "")
        if fut is not None and not fut.done():
            fut.get_loop().call_soon_threadsafe(lambda: fut.done() or fut.set_result((action, sdp)))
        if action in ("accept", "terminate", "reject"):
            self._add(to, type="call_state", state=action)


def _payload(kind: str, item: dict) -> dict:
    """Même forme que les webhooks de Meta : le simulateur emprunte exactement le même chemin."""
    return {"object": "whatsapp_business_account", "entry": [{"id": "simulateur", "changes": [
        {"field": kind, "value": {"messaging_product": "whatsapp", "metadata": {}, kind: [item]}}]}]}


_channels: dict[str, Channel] = {}
_tasks: set[asyncio.Task] = set()
_telegram: list[TelegramBot] = []   # le bot partage ce programme : les modèles de voix ne sont chargés qu'une fois


def channel(name: str) -> Channel:
    if name not in _channels:
        if name == "simulateur":
            _channels[name] = Channel(SimTransport(), [])
        else:
            token = read_env("WHATSAPP_TOKEN")
            if not (token and PHONE_NUMBER_ID):
                raise HTTPException(503, "WhatsApp non configuré : WHATSAPP_TOKEN et WHATSAPP_PHONE_NUMBER_ID")
            stun = os.environ.get("WHATSAPP_STUN", "stun:stun.l.google.com:19302")
            _channels[name] = Channel(CloudApi(token, PHONE_NUMBER_ID), [stun] if stun else [])
    return _channels[name]


def _background(coro) -> None:
    """Meta attend un 200 rapide : le traitement continue après la réponse."""
    task = asyncio.create_task(coro)
    _tasks.add(task)

    def done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if not t.cancelled() and t.exception():
            log.warning("événement non traité : %s", t.exception().__class__.__name__)

    task.add_done_callback(done)


@asynccontextmanager
async def lifespan(_: FastAPI):
    ok, why = voice_status()
    log.info("voix : %s", why)
    if ok:  # chargement au démarrage : le premier appel est décroché sans attendre
        await asyncio.to_thread(get_speech)
    if simulator_enabled():
        log.info("simulateur : http://localhost:%s/simulateur", os.environ.get("WHATSAPP_PORT", "8002"))
    if telegram_enabled():
        bot = TelegramBot(read_env("TELEGRAM_BOT_TOKEN"))
        _telegram.append(bot)
        threading.Thread(target=bot.run, daemon=True, name="telegram").start()
    yield
    while _telegram:
        _telegram.pop().stop()
    for ch in _channels.values():
        if ch.calls is not None:
            await ch.calls.close_all()


app = FastAPI(title="MaintiDoc — WhatsApp", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def tunnel_only_reaches_the_webhook(request: Request, call_next):
    """Un tunnel (cloudflared, ngrok) ajoute toujours X-Forwarded-For : par Internet, seul /webhook est accessible.
    L'assistante et le simulateur restent réservés à ce PC et au réseau local."""
    if request.url.path != "/webhook" and "x-forwarded-for" in request.headers:
        return PlainTextResponse("Introuvable", status_code=404)
    return await call_next(request)


@app.get("/health")
def health() -> dict:
    ok, why = voice_status()
    return {"status": "ok", "meta_configure": bool(read_env("WHATSAPP_TOKEN") and PHONE_NUMBER_ID), "voix": why,
            "appels_possibles": ok, "simulateur": simulator_enabled(),
            "telegram": {"nom": _telegram[0].username, "etat": _telegram[0].state} if _telegram else None,
            "appels_en_cours": sum(len(c.calls.calls) for c in _channels.values() if c.calls is not None)}


@app.get("/appel")
def call_link() -> RedirectResponse:
    """Lien direct : ouvre WhatsApp sur l'appel du numéro MaintiDoc (téléphone uniquement)."""
    if not PUBLIC_NUMBER:
        raise HTTPException(404, "WHATSAPP_NUMBER non configuré")
    return RedirectResponse(f"https://wa.me/call/{PUBLIC_NUMBER}")


@app.get("/webhook")
def verify(request: Request) -> PlainTextResponse:
    q, expected = request.query_params, read_env("WHATSAPP_VERIFY_TOKEN")
    if expected and q.get("hub.mode") == "subscribe" and secrets.compare_digest(
            q.get("hub.verify_token", "").encode(), expected.encode()):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403, "Jeton de vérification incorrect")


@app.post("/webhook")
async def webhook(request: Request) -> dict:
    body = await request.body()
    if not valid_signature(read_env("WHATSAPP_APP_SECRET"), body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(403, "Signature invalide")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(400, "JSON attendu") from None
    _background(channel("meta").dispatch(payload, PHONE_NUMBER_ID))
    return {"received": True}


# ---- Routes du simulateur ------------------------------------------------------
def _sim(session: str) -> tuple[Channel, str]:
    if not simulator_enabled():
        raise HTTPException(404, "Simulateur désactivé")
    if not SIM_SESSION_RE.match(session or ""):
        raise HTTPException(400, "Session invalide")
    return channel("simulateur"), f"sim-{session}"


@app.get("/simulateur", response_class=HTMLResponse)
def simulator() -> str:
    if not simulator_enabled():
        raise HTTPException(404, "Simulateur désactivé")
    return (Path(__file__).parent / "simulateur.html").read_text(encoding="utf-8")


@app.get("/assistante", response_class=HTMLResponse)
def assistant_page() -> str:
    """Assistante avec avatar : intégrée à l'application web, ou ouverte sur un téléphone du même réseau."""
    if not simulator_enabled():
        raise HTTPException(404, "Assistante désactivée")
    return (Path(__file__).parent / "assistante.html").read_text(encoding="utf-8")


@app.get("/assistante/telephone")
def phone_address(session: str) -> dict:
    """Adresse à ouvrir sur le téléphone (None si l'accès téléphone n'est pas activé)."""
    _sim(session)
    return {"url": phone_access.url()}


@app.post("/simulateur/message")
async def sim_message(session: str = Form(...), text: str = Form(default=""), button: str = Form(default=""),
                      image: Optional[UploadFile] = File(default=None),
                      audio: Optional[UploadFile] = File(default=None)) -> dict:
    ch, phone = _sim(session)
    msg: dict = {"from": phone, "id": f"sim.{secrets.token_hex(8)}", "timestamp": str(int(time.time()))}
    upload = image or audio
    if upload is not None:
        data = await upload.read(MAX_MEDIA + 1)
        if len(data) > MAX_MEDIA:
            raise HTTPException(413, "Fichier trop volumineux")
        kind = "image" if image else "audio"
        msg |= {"type": kind, kind: {"id": ch.transport._keep(data), **({"caption": text} if image and text else {})}}
    elif button:
        msg |= {"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": button}}}
    else:
        msg |= {"type": "text", "text": {"body": text}}
    _background(ch.dispatch(_payload("messages", msg)))
    return {"received": True}


@app.get("/simulateur/evenements")
def sim_events(session: str, depuis: int = 0) -> dict:
    ch, phone = _sim(session)
    return {"linked": phone in ch.assistant.sessions, "name": ch.assistant.names.get(phone, ""),
            "events": ch.transport.events.get(phone, [])[max(0, depuis):]}


@app.get("/simulateur/media/{key}")
def sim_media(key: str, session: str) -> Response:
    ch, _ = _sim(session)
    data = ch.transport.media.get(key)
    if data is None:
        raise HTTPException(404, "Média indisponible")
    return Response(data, media_type="audio/ogg" if data[:4] == b"OggS" else "image/png")


class SimCall(BaseModel):
    session: str
    sdp: str = ""
    call_id: str = ""


@app.post("/simulateur/appel")
async def sim_call(body: SimCall) -> dict:
    ch, phone = _sim(body.session)
    call_id = f"wacid.sim.{secrets.token_hex(8)}"
    fut = ch.transport.answers[call_id] = asyncio.get_running_loop().create_future()
    ch.transport.owners[call_id] = phone
    _background(ch.dispatch(_payload("calls", {
        "id": call_id, "from": phone, "event": "connect", "direction": "USER_INITIATED",
        "timestamp": str(int(time.time())), "session": {"sdp_type": "offer", "sdp": body.sdp}})))
    try:
        action, sdp = await asyncio.wait_for(fut, 30)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Pas de réponse") from None
    finally:
        ch.transport.answers.pop(call_id, None)
    if not sdp:
        raise HTTPException(409, "Appel refusé : voir la conversation")
    return {"call_id": call_id, "sdp": sdp, "action": action}


@app.post("/assistante/rappel")
async def call_me(body: SimCall) -> dict:
    """« Appelez-moi » : fait sonner la page de l'assistante ouverte avec cette session (PC ou téléphone)."""
    ch, phone = _sim(body.session)
    if phone not in ch.assistant.sessions:
        raise HTTPException(403, "Compte non relié")
    await ch.ring(phone)
    return {"ringing": True}


@app.post("/assistante/rappel-whatsapp")
async def call_me_on_whatsapp(body: SimCall) -> dict:
    """Vrai appel WhatsApp vers le numéro relié au MÊME compte que cette session."""
    ch, phone = _sim(body.session)
    user = ch.assistant.users.get(phone)
    if user is None:
        raise HTTPException(403, "Compte non relié")
    meta = channel("meta")
    number = next((p for p, u in meta.assistant.users.items() if u == user), None)
    if number is None:
        raise HTTPException(409, "Aucun numéro WhatsApp relié à ce compte : envoyez d'abord un code depuis WhatsApp")
    _background(meta.ring(number))
    return {"ringing": True}


@app.post("/simulateur/raccrocher")
async def sim_hangup(body: SimCall) -> dict:
    ch, phone = _sim(body.session)
    if ch.transport.owners.get(body.call_id) == phone:
        await ch.dispatch(_payload("calls", {"id": body.call_id, "from": phone, "event": "terminate",
                                             "timestamp": str(int(time.time()))}))
    return {"ended": True}


@app.get("/simulateur/voix")
async def sim_voice(session: str, texte: str) -> Response:
    """Question de démonstration dite par une voix de synthèse : utile sans micro ou dans une salle bruyante."""
    _sim(session)
    if not voice_status()[0]:
        raise HTTPException(503, voice_status()[1])
    samples, rate = await asyncio.to_thread(lambda: get_speech().synthesize(texte[:200]))
    return Response(await asyncio.to_thread(encode_audio, samples, rate, "wav"), media_type="audio/wav")


def main() -> None:
    if "--activer-appels" in sys.argv:
        api = CloudApi(read_env("WHATSAPP_TOKEN"), PHONE_NUMBER_ID)
        print("Appels activés :", api.enable_calling())
        return
    if "--verifier" in sys.argv:
        for name in ("WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN"):
            print(f"{name} : {'rempli' if read_env(name) else 'VIDE'}")
        print(f"WHATSAPP_PHONE_NUMBER_ID : {PHONE_NUMBER_ID or 'VIDE'}")
        if read_env("WHATSAPP_TOKEN") and PHONE_NUMBER_ID:
            print(json.dumps(CloudApi(read_env("WHATSAPP_TOKEN"), PHONE_NUMBER_ID).status(), ensure_ascii=False, indent=2))
        return
    import uvicorn

    # localhost par défaut : le tunnel HTTPS (ngrok, cloudflared) ou Docker relaie le webhook
    main_server = uvicorn.Server(uvicorn.Config(app, host=os.environ.get("WHATSAPP_HOST", "127.0.0.1"),
                                                port=int(os.environ.get("WHATSAPP_PORT", "8002"))))
    asyncio.run(phone_access.serve(app, main_server, enabled=simulator_enabled()))


if __name__ == "__main__":
    main()
