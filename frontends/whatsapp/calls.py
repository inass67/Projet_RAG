"""Appel vocal WhatsApp : l'utilisateur appelle, MaintiDoc écoute, cherche dans le manuel et répond à voix haute.

    webhook « connect » (offre SDP) ─► pre_accept (réponse SDP) ─► WebRTC connecté ─► accept ─► accueil
    boucle : écoute ─► VAD (fin de phrase) ─► transcription ─► API MaintiDoc ─► synthèse ─► réponse parlée
    MaintiDoc appelle : autorisation ─► offre SDP ─► webhook « connect » (réponse) ─► « ACCEPTED » ─► accueil
    webhook « terminate », « au revoir », silence prolongé ou durée maximale ─► fin

Choix de sécurité :
  - numéro non relié à un compte : aucun contenu, l'appel explique comment relier le numéro puis se termine ;
  - un ticket n'est JAMAIS validé à l'oral (une erreur de reconnaissance suffirait) : boutons dans la conversation ;
  - aucun enregistrement : l'audio reste en mémoire le temps de la transcription.
"""
from __future__ import annotations

import asyncio
import fractions
import logging
import os
import re
import time
from typing import Optional

import numpy as np

from frontends.whatsapp.assistant import Assistant, small_talk, spoken_answer, without_greeting
from frontends.whatsapp.cloud_api import NO_CALL_PERMISSION
from frontends.whatsapp.speech import CALL_RATE, RATE, Speech, resample

log = logging.getLogger("maintidoc.whatsapp.appel")
MAX_CALLS = int(os.environ.get("WHATSAPP_MAX_CALLS", "2"))
MAX_CALL_S = int(os.environ.get("WHATSAPP_MAX_CALL_S", "600"))
SILENCE_S = 45           # sans parole : relance, puis fin de l'appel
RING_S = 60              # sans réponse, MaintiDoc arrête de faire sonner
CONNECT_S = 8            # attente de la connexion WebRTC avant d'accepter
STILL_WORKING_S = 9      # « je cherche encore » si le modèle est lent
FRAME = CALL_RATE // 50  # 20 ms

BYE_RE = re.compile(r"\b(au revoir|raccroche[rz]?|fin de l'appel|termine[rz]? l'appel|bonne journée)\b", re.I)
REPEAT_RE = re.compile(r"^\W*(répète[rz]?|peux-tu répéter|pouvez-vous répéter|pardon)\b", re.I)
APPROVE_RE = re.compile(r"^\W*(oui\W+)?(j'|je )?(approuve[rz]?|valide[rz]?|confirme[rz]?|rejette|rejeter)\b", re.I)
GREETING = ("Bonjour {name}, ici MaintiDoc, l'assistant automatique de maintenance. Posez votre question après ce message. "
            "Les sources vous sont envoyées par écrit dans la conversation.")
NOT_LINKED = ("Bonjour, ici MaintiDoc. Votre numéro n'est pas relié à un compte. Dans l'application web, demandez un code, "
              "envoyez-le dans la conversation WhatsApp, puis rappelez. Au revoir.")


def filter_answer_sdp(sdp: str) -> str:
    """WhatsApp n'accepte que l'empreinte DTLS SHA-256 ; aiortc en publie trois. Fins de ligne CRLF (RFC 8866)."""
    lines = [ln for ln in sdp.splitlines()
             if not (ln.startswith("a=fingerprint:") and not ln.lower().startswith("a=fingerprint:sha-256"))]
    return "\r\n".join(lines) + "\r\n"


def make_voice_track():
    """Piste audio sortante : diffuse les échantillons en attente, sinon du silence, au rythme réel (20 ms)."""
    from aiortc import MediaStreamTrack
    from av import AudioFrame

    class VoiceTrack(MediaStreamTrack):
        kind = "audio"

        def __init__(self) -> None:
            super().__init__()
            self._buffer = np.zeros(0, dtype=np.int16)
            self._pts, self._start = 0, None

        def play(self, samples: np.ndarray, rate: int) -> None:
            pcm = np.clip(resample(samples, rate, CALL_RATE) * 32767, -32768, 32767).astype(np.int16)
            self._buffer = np.concatenate([self._buffer, pcm])

        @property
        def remaining_s(self) -> float:
            return len(self._buffer) / CALL_RATE

        async def recv(self):
            if self._start is None:
                self._start = time.monotonic()
            delay = self._start + self._pts / CALL_RATE - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            chunk, self._buffer = self._buffer[:FRAME], self._buffer[FRAME:]
            if len(chunk) < FRAME:
                chunk = np.concatenate([chunk, np.zeros(FRAME - len(chunk), dtype=np.int16)])
            frame = AudioFrame.from_ndarray(chunk[None, :], format="s16", layout="mono")
            frame.sample_rate, frame.pts, frame.time_base = CALL_RATE, self._pts, fractions.Fraction(1, CALL_RATE)
            self._pts += FRAME
            return frame

    return VoiceTrack()


class CallSession:
    def __init__(self, manager: "CallManager", call_id: str, phone: str) -> None:
        self.m, self.id, self.phone = manager, call_id, phone
        self.pc = None
        self.voice = make_voice_track()
        self.busy = True            # True : MaintiDoc parle ou réfléchit, le micro est ignoré (évite l'écho)
        self.closed = False
        self.last_text = ""
        self.last_activity = time.monotonic()
        self.tasks: set[asyncio.Task] = set()
        self._speaking = asyncio.Lock()
        self.started = False
        self.picked_up = asyncio.Event()   # appel sortant : la personne a décroché

    def spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.warning("appel : tâche interrompue (%s)", task.exception().__class__.__name__)

    # ---- Établissement -----------------------------------------------------
    def _open(self) -> asyncio.Event:
        """Connexion WebRTC et ses événements, communs aux appels entrants et sortants."""
        from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection

        self.pc = RTCPeerConnection(RTCConfiguration([RTCIceServer(urls=u) for u in self.m.ice_servers]))
        connected = asyncio.Event()

        @self.pc.on("connectionstatechange")
        async def _state() -> None:
            if self.pc.connectionState == "connected":
                connected.set()
            elif self.pc.connectionState in ("failed", "closed"):
                connected.set()
                await self.m.end(self.id, notify=self.pc.connectionState == "failed")

        @self.pc.on("track")
        def _track(track) -> None:
            if track.kind == "audio":
                self.spawn(self._listen(track))

        return connected

    async def start(self, offer_sdp: str) -> None:
        from aiortc import RTCSessionDescription

        connected = self._open()
        await self.pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        self.pc.addTrack(self.voice)
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        answer = filter_answer_sdp(self.pc.localDescription.sdp)
        await asyncio.to_thread(self.m.transport.call_action, self.id, "pre_accept", answer)
        try:
            await asyncio.wait_for(connected.wait(), CONNECT_S)
        except asyncio.TimeoutError:
            log.info("connexion WebRTC lente : acceptation sans attendre davantage")
        if self.closed:
            return
        await asyncio.to_thread(self.m.transport.call_action, self.id, "accept", answer)
        self._begin()

    async def dial(self) -> str:
        """Appel sortant : envoie l'offre SDP et renvoie l'identifiant donné par Meta."""
        self._open()
        self.pc.addTrack(self.voice)
        await self.pc.setLocalDescription(await self.pc.createOffer())
        offer = filter_answer_sdp(self.pc.localDescription.sdp)
        return await asyncio.to_thread(self.m.transport.start_call, self.phone, offer)

    async def answered(self, answer_sdp: str) -> None:
        from aiortc import RTCSessionDescription

        if self.pc.signalingState == "have-local-offer":
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))

    async def wait_pick_up(self) -> None:
        try:
            await asyncio.wait_for(self.picked_up.wait(), RING_S)
        except asyncio.TimeoutError:
            self.spawn(self.m.end(self.id, notify=True))
            return
        self._begin()

    def _begin(self) -> None:
        if self.started or self.closed:
            return
        self.started = True
        self.last_activity = time.monotonic()
        self.spawn(self._conversation_start())
        self.spawn(self._watchdog())

    async def _conversation_start(self) -> None:
        if self.phone not in self.m.assistant.sessions:
            await self.say(NOT_LINKED)
            await self.m.end(self.id, notify=True)
            return
        name = self.m.assistant.names.get(self.phone, "").split(" (")[0]
        await self.say(GREETING.format(name=name))
        self._ready()

    def _ready(self) -> None:
        self.busy = False
        self.last_activity = time.monotonic()
        self._show(state="listening")

    def _show(self, **event) -> None:
        """Sous-titres et état pour l'avatar."""
        self.m.transport.live(self.phone, type="assistant", **event)

    # ---- Parole --------------------------------------------------------------
    async def say(self, text: str) -> None:
        """Synthétise, diffuse et attend la fin de la diffusion."""
        async with self._speaking:
            if self.closed:
                return
            samples, rate = await asyncio.to_thread(self.m.speech.synthesize, text)
            self._show(state="speaking", text=text)
            self.voice.play(samples, rate)
            while not self.closed and self.voice.remaining_s > 0:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.25)
            self.last_activity = time.monotonic()

    async def _listen(self, track) -> None:
        import av
        from aiortc.mediastreams import MediaStreamError

        resampler = av.AudioResampler(format="fltp", layout="mono", rate=RATE)
        vad = self.m.speech.new_vad()
        window, buf = 512, np.zeros(0, dtype=np.float32)
        while not self.closed:
            try:
                frame = await track.recv()
            except MediaStreamError:
                return
            chunks = [f.to_ndarray()[0] for f in resampler.resample(frame)]
            if self.busy or self.voice.remaining_s > 0:
                if len(buf) or vad.is_speech_detected():
                    vad.reset()
                    buf = buf[:0]
                continue
            buf = np.concatenate([buf, *chunks])
            while len(buf) >= window:
                vad.accept_waveform(buf[:window])
                buf = buf[window:]
            if vad.is_speech_detected():
                self.last_activity = time.monotonic()
            if not vad.empty():
                samples = np.array(vad.front.samples, dtype=np.float32)
                vad.pop()
                self.busy = True
                self.spawn(self._turn(samples))

    async def _turn(self, samples: np.ndarray) -> None:
        self._show(state="thinking")
        try:
            text = await asyncio.to_thread(self.m.speech.transcribe, samples)
            await self.reply(text)
        finally:
            if not self.closed:
                self._ready()

    async def reply(self, text: str) -> None:
        """Un tour de conversation, à partir du texte reconnu."""
        if len(re.sub(r"\W", "", text)) < 3:
            return
        if BYE_RE.search(text) and len(text) < 60:
            await self.say("Au revoir, bonne intervention.")
            await self.m.end(self.id, notify=True)
            return
        if REPEAT_RE.match(text) and len(text) < 50:
            await self.say(self.last_text or "Je n'ai encore rien dit. Posez votre question.")
            return
        if APPROVE_RE.match(text) and any(p["phone"] == self.phone for p in self.m.assistant.pending.values()):
            await self.say("Par sécurité, je ne valide pas un ticket à l'oral. Relisez-le dans la conversation, puis touchez "
                           "Approuver ou Rejeter.")
            return
        assistant = self.m.assistant
        await asyncio.to_thread(assistant._safe_send, self.phone, f"🎤 Question posée pendant l'appel : « {text} »")
        polite = small_talk(text, assistant.names.get(self.phone, ""))
        if polite:
            await asyncio.to_thread(assistant._safe_send, self.phone, polite)
            self.last_text = polite
            await self.say(polite)
            return
        text = without_greeting(text)
        work = asyncio.create_task(asyncio.to_thread(assistant.answer, self.phone, text))
        await self.say(f"{text.rstrip(' .?!')}. Je consulte le manuel.")  # l'utilisateur entend ce qui a été compris
        self._show(state="thinking")
        while not work.done():
            done, _ = await asyncio.wait({work}, timeout=STILL_WORKING_S)
            if not done:
                await self.say("Je cherche encore, un instant.")
                self._show(state="thinking")
        resp = work.result()
        if resp is None and self.phone not in assistant.sessions:
            await self.say("Votre session a expiré. Reliez à nouveau votre numéro depuis l'application web. Au revoir.")
            await self.m.end(self.id, notify=True)
            return
        self.last_text = spoken_answer(resp) if resp else "Une erreur est survenue. Le détail est dans la conversation."
        await self.say(self.last_text)

    # ---- Fin ------------------------------------------------------------------
    async def _watchdog(self) -> None:
        start, warned = time.monotonic(), False
        while not self.closed:
            await asyncio.sleep(1)
            now = time.monotonic()
            if now - start > MAX_CALL_S:
                await self.say("La durée maximale de l'appel est atteinte. Au revoir.")
                await self.m.end(self.id, notify=True)
                return
            if self.busy:
                continue
            if now - self.last_activity > SILENCE_S:
                if warned:
                    await self.say("Je n'entends plus rien, je termine l'appel. Au revoir.")
                    await self.m.end(self.id, notify=True)
                    return
                warned = True
                await self.say("Êtes-vous toujours là ? Vous pouvez poser une autre question.")
                self._show(state="listening")

    async def close(self) -> None:
        self.closed = True
        current = asyncio.current_task()
        for t in list(self.tasks):
            if t is not current:
                t.cancel()
        if self.pc is not None:
            await self.pc.close()


class CallManager:
    def __init__(self, transport, assistant: Assistant, speech: Speech, ice_servers: Optional[list[str]] = None) -> None:
        self.transport, self.assistant, self.speech = transport, assistant, speech
        self.ice_servers = ice_servers or []
        self.calls: dict[str, CallSession] = {}
        self.ended: dict[str, float] = {}   # Meta ne garantit pas l'ordre : « terminate » peut précéder « connect »
        self.early: dict[str, list[tuple[str, str]]] = {}
        self.loop = asyncio.get_running_loop()

    async def connect(self, call: dict) -> None:
        call_id, phone = call["id"], call["from"]
        if call_id in self.calls or call_id in self.ended:
            return
        if len(self.calls) >= MAX_CALLS or any(c.phone == phone for c in self.calls.values()):
            await asyncio.to_thread(self.transport.call_action, call_id, "reject")
            await asyncio.to_thread(self.assistant._safe_send, phone, "MaintiDoc est déjà en ligne. Rappelez dans un "
                                    "instant ou écrivez votre question ici.")
            return
        session = self.calls[call_id] = CallSession(self, call_id, phone)
        try:
            await session.start(call["session"]["sdp"])
        except Exception as exc:
            log.warning("appel non établi : %s : %s", exc.__class__.__name__, exc)
            await self.end(call_id, notify=True)

    async def dial(self, phone: str) -> None:
        """MaintiDoc appelle un numéro RELIÉ. Sans autorisation d'appel, WhatsApp affiche d'abord sa demande."""
        send = self.assistant._safe_send
        if phone not in self.assistant.sessions:
            return
        if len(self.calls) >= MAX_CALLS or any(c.phone == phone for c in self.calls.values()):
            await asyncio.to_thread(send, phone, "Un appel est déjà en cours. Réessayez dans un instant.")
            return
        key = f"sortant:{phone}"        # réserve la ligne en attendant l'identifiant de Meta
        session = self.calls[key] = CallSession(self, key, phone)
        try:
            call_id = await session.dial()
        except Exception as exc:
            self.calls.pop(key, None)
            await session.close()
            if NO_CALL_PERMISSION in str(exc):
                await asyncio.to_thread(self.transport.ask_call_permission, phone,
                                        "Autorisez MaintiDoc à vous appeler pour répondre à vos questions à l'oral.")
                return
            log.warning("appel sortant refusé : %s", exc)
            await asyncio.to_thread(send, phone, "Je ne peux pas vous appeler pour le moment. Appelez-moi depuis cette "
                                                 "conversation, ou écrivez votre question.")
            return
        self.calls.pop(key, None)
        if session.closed or call_id in self.ended:
            await session.close()
            return
        session.id = call_id
        self.calls[call_id] = session
        for event, value in self.early.pop(call_id, []):
            await self.progress(call_id, event, value)
        session.spawn(session.wait_pick_up())

    async def progress(self, call_id: str, event: str, value: str = "") -> None:
        """Suite d'un appel sortant : réponse SDP (« connect ») puis « ACCEPTED », parfois avant la fin de dial()."""
        session = self.calls.get(call_id)
        if session is None:
            if call_id not in self.ended and len(self.early) < 50:
                self.early.setdefault(call_id, []).append((event, value))
            return
        if event == "connect":
            await session.answered(value)
        elif event == "ACCEPTED":
            session.picked_up.set()

    async def end(self, call_id: str, notify: bool = False) -> None:
        """notify=True : c'est MaintiDoc qui raccroche, WhatsApp doit en être informé."""
        now = time.time()
        self.ended = {k: t for k, t in self.ended.items() if now - t < 3600} | {call_id: now}
        session = self.calls.pop(call_id, None)
        if session is None:
            return
        if notify:
            try:
                await asyncio.to_thread(self.transport.call_action, call_id, "terminate")
            except Exception as exc:
                log.info("fin d'appel non signalée : %s", exc)
        await session.close()

    def announce_decision(self, phone: str, resp: dict) -> None:
        """Bouton Approuver / Rejeter touché pendant l'appel : confirmation à voix haute (appelé depuis un autre thread)."""
        for c in self.calls.values():
            if c.phone == phone:
                asyncio.run_coroutine_threadsafe(c.say(spoken_answer(resp)), self.loop)

    async def close_all(self) -> None:
        for call_id in list(self.calls):
            await self.end(call_id, notify=True)
