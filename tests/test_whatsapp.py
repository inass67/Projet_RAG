"""Étiquette 7 — WhatsApp : signature, liaison du compte, messages, validation des tickets, voix et appel WebRTC.

Seul le réseau de Meta est remplacé. L'API MaintiDoc et l'agent sont réels ; la voix est remplacée par une voix factice
(les modèles pèsent 560 Mo) sauf dans test_real_speech_roundtrip, exécuté si « make voix » a été lancé.
"""
import asyncio
import hashlib
import hmac
import json
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from frontends.common import ApiClient, split_text  # noqa: E402
from frontends.whatsapp.assistant import Assistant, small_talk, spoken_answer, without_greeting  # noqa: E402
from frontends.whatsapp.cloud_api import CloudApi, valid_signature  # noqa: E402
from frontends.whatsapp.speech import normalize_transcript, speakable, voice_status  # noqa: E402

PHONE = "212600000001"


class FakeTransport:
    def __init__(self):
        self.sent, self.media, self.actions = [], {}, []

    def send_text(self, to, text):
        self.sent.append((to, "text", text))

    def send_buttons(self, to, text, buttons):
        self.sent.append((to, "buttons", buttons))

    def send_image(self, to, data, caption):
        self.sent.append((to, "image", data))

    def send_voice(self, to, ogg):
        self.sent.append((to, "voice", ogg))

    def send_call_button(self, to, text):
        self.sent.append((to, "call", text))

    def mark_read(self, message_id):
        pass

    def download_media(self, media_id):
        return self.media[media_id]

    def call_action(self, call_id, action, sdp=None):
        self.actions.append((call_id, action, sdp))

    def live(self, to, **event):
        pass

    def texts(self):
        return "\n".join(c for _, k, c in self.sent if k == "text")


@pytest.fixture()
def api(settings, agent, tmp_path, monkeypatch):
    """Vraie API FastAPI ; ApiClient (requests) est redirigé vers elle sans ouvrir de port."""
    import maintidoc.api.main as main
    from maintidoc.api.backend import Backend

    s = settings.__class__(**{**vars(settings), "audit_log_path": tmp_path / "audit.jsonl", "quota_per_minute": 100,
                              "checkpoint_db_path": tmp_path / "state" / "c.sqlite"})
    b = Backend(s, agent=agent)
    monkeypatch.setattr(main, "backend", lambda: b)
    client = TestClient(main.app)

    class Bridge:
        @staticmethod
        def get(url, timeout=None, **kw):
            return client.get(url, **kw)

        @staticmethod
        def post(url, timeout=None, **kw):
            return client.post(url, **kw)

    monkeypatch.setattr("frontends.common.requests", Bridge)
    return b


@pytest.fixture()
def chat(api):
    t = FakeTransport()
    return t, Assistant(t, lambda: ApiClient("http://testserver"))


def text(body, phone=PHONE):
    return {"from": phone, "type": "text", "text": {"body": body}}


def link(api, assistant, user="tech.amine", pwd="Amine-Demo-2026", phone=PHONE):
    code = api.create_link_code(api.login(user, pwd)["access_token"])["code"]
    assistant.handle_message(text(code, phone))
    return code


# ---- Sécurité du canal ------------------------------------------------------
def test_signature_is_mandatory():
    body = b'{"a":1}'
    good = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert valid_signature("secret", body, good)
    assert not valid_signature("secret", body + b" ", good)
    assert not valid_signature("", body, "sha256=" + hmac.new(b"", body, hashlib.sha256).hexdigest())  # secret absent
    assert not valid_signature("secret", body, None)


def test_webhook_verification_and_rejection(monkeypatch):
    import frontends.whatsapp.server as server

    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "jeton-de-test")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "secret-de-test")
    for name in ("WHATSAPP_VERIFY_TOKEN_FILE", "WHATSAPP_APP_SECRET_FILE"):
        monkeypatch.delenv(name, raising=False)
    c = TestClient(server.app)  # sans « with » : les modèles de voix ne sont pas chargés
    q = {"hub.mode": "subscribe", "hub.challenge": "42"}
    assert c.get("/webhook", params={**q, "hub.verify_token": "jeton-de-test"}).text == "42"
    assert c.get("/webhook", params={**q, "hub.verify_token": "faux"}).status_code == 403
    assert c.post("/webhook", json={}, headers={"X-Hub-Signature-256": "sha256=00"}).status_code == 403


def test_simulator_disabled_in_production(monkeypatch):
    import frontends.whatsapp.server as server

    monkeypatch.setattr(server.settings, "environment", "production")
    c = TestClient(server.app)
    assert c.get("/simulateur").status_code == 404
    assert c.get("/simulateur/evenements", params={"session": "a" * 20}).status_code == 404


def test_unlinked_number_gets_nothing(chat):
    t, a = chat
    a.handle_message(text("Que signifie l'alarme AL-01 ?"))
    assert "pas encore relié" in t.texts() and "DIAG-FC-01" not in t.texts()


def test_link_code_is_single_use_and_hashed(api, chat):
    t, a = chat
    code = link(api, a)
    assert "Numéro relié" in t.texts() and PHONE in a.sessions
    a.handle_message(text(code, "212600000002"))
    assert "212600000002" not in a.sessions and "invalide ou expiré" in t.texts()
    assert code not in api.settings.audit_log_path.read_text()
    assert {"link_code_created", "link_channel"} <= {e["event"] for e in api.audit.entries()}


def test_link_code_expiry_and_attempt_limit(api, chat, monkeypatch):
    import maintidoc.security.link_codes as lc

    t, a = chat
    with monkeypatch.context() as m:
        m.setattr(lc, "TTL_S", -1)
        link(api, a)
    assert PHONE not in a.sessions
    for _ in range(5):
        a.handle_message(text("ABCD-EFGH"))
    assert "Trop d'essais" in t.texts()


# ---- Conversation -----------------------------------------------------------
def test_question_with_sources_and_figure(api, chat):
    t, a = chat
    link(api, a)
    a.handle_message(text("Que signifie l'alarme AL-01 ?"))
    assert "SAN-MAN-001 p.5" in t.texts()
    assert any(k == "image" and c[:4] == b"\x89PNG" for _, k, c in t.sent)


def test_photo_question(api, chat):
    from maintidoc.config import ROOT

    t, a = chat
    link(api, a)
    t.media["m1"] = (ROOT / "data" / "eval" / "photos" / "san_AL-02.png").read_bytes()
    a.handle_message({"from": PHONE, "type": "image", "image": {"id": "m1", "caption": "Que signifie ce code ?"}})
    assert "AL-02" in t.texts()


def test_ticket_needs_the_owner_button(api, chat, maintenance):
    t, a = chat
    link(api, a)
    link(api, a, "resp.sara", "Sara-Demo-2026", "212600000002")
    a.handle_message(text("Alarme AL-01 sur la fabric A : consulte l'historique et prépare un ticket"))
    ok = next(c for _, k, c in t.sent if k == "buttons")[0][0]
    draft = t.texts()
    assert "Description :" in draft and maintenance.tickets() == []
    press = {"type": "interactive", "interactive": {"button_reply": {"id": ok}}}
    a.handle_message({**press, "from": "212600000002"})      # un autre numéro ne peut pas approuver
    assert maintenance.tickets() == []
    a.handle_message({**press, "from": PHONE})
    assert len(maintenance.tickets()) == 1
    a.handle_message({**press, "from": PHONE})               # deuxième appui : aucun doublon
    assert len(maintenance.tickets()) == 1 and "plus disponible" in t.texts()


def test_logout_revokes_session(api, chat):
    t, a = chat
    link(api, a)
    a.handle_message(text("deconnexion"))
    a.handle_message(text("AL-01 ?"))
    assert PHONE not in a.sessions and "pas encore relié" in t.texts()


def test_split_text_keeps_everything():
    src = " ".join(f"mot{i}" for i in range(900))
    parts = split_text(src, 1000)
    assert all(len(p) <= 1000 for p in parts) and " ".join(parts) == src


# ---- Voix ---------------------------------------------------------------------
@pytest.mark.parametrize("heard,expected", [
    ("Que signifie l'alarme à F01 ?", "Que signifie l'alarme AL-01 ?"), ("alarme B03", "alarme B03"),
    ("Que signifie l'alarma L01?", "AL-01"), ("alarme à L01", "AL-01"), ("l'alarme Al01", "AL-01"),
    ("A L zéro quatre", "AL-04"), ("l'alarme à L0, 1", "AL-01"), ("disque B zéro trois", "B03"),
    ("sur la fabrique A", "fabric A"), ("l'incident 117", "INC-117")])
def test_dictated_codes(heard, expected):
    assert expected in normalize_transcript(heard)


def test_ordinary_speech_is_unchanged():
    assert normalize_transcript("Il y a 25 disques dans la baie") == "Il y a 25 disques dans la baie"


def test_spoken_answer_is_short_and_readable(api):
    tok = api.login("tech.amine", "Amine-Demo-2026")["access_token"]
    said = speakable(spoken_answer(api.ask(tok, "Que signifie l'alarme AL-01 ?").model_dump()))
    assert "A L zéro un" in said and "page 5" in said and "[S1]" not in said and "**" not in said and len(said) < 700
    draft = spoken_answer(api.ask(tok, "Alarme AL-01 sur la fabric A : prépare un ticket").model_dump())
    assert "Rien n'est encore créé" in draft


def test_real_speech_roundtrip():
    ok, why = voice_status()
    if not ok:
        pytest.skip(why)
    from frontends.whatsapp.speech import decode_audio, encode_audio, get_speech

    speech = get_speech()
    samples, rate = speech.synthesize("Que faire en cas d'alarme AL-04 ?")
    assert "AL-04" in speech.transcribe(decode_audio(encode_audio(samples, rate, "ogg")))


# ---- Signalisation et appel ------------------------------------------------------
def test_cloud_api_payloads(monkeypatch):
    calls = []

    class R:
        status_code, content = 200, b"{}"

        @staticmethod
        def json():
            return {"success": True}

    monkeypatch.setattr("frontends.whatsapp.cloud_api.requests.post",
                        lambda url, **kw: calls.append((url, kw["json"], kw["headers"])) or R)
    c = CloudApi("jeton", "123", version="v26.0")
    c.call_action("wacid.1", "accept", "v=0")
    c.call_action("wacid.1", "terminate")
    c.send_buttons(PHONE, "x" * 3000, [("ok:1", "Approuver"), ("no:1", "Rejeter")])
    url, body, headers = calls[0]
    assert url == "https://graph.facebook.com/v26.0/123/calls" and headers["Authorization"] == "Bearer jeton"
    assert body == {"messaging_product": "whatsapp", "call_id": "wacid.1", "action": "accept",
                    "session": {"sdp_type": "answer", "sdp": "v=0"}}
    assert "session" not in calls[1][1] and len(calls[2][1]["interactive"]["body"]["text"]) == 1024


class FakeVad:
    """Coupe après 0,5 s de silence : suffisant pour une tonalité de test."""

    def __init__(self):
        self.reset()
        self.out = []

    def reset(self):
        self.voice, self.quiet = 0, 0

    def accept_waveform(self, x):
        if abs(x).max() > 0.05:
            self.voice, self.quiet = self.voice + len(x), 0
        elif self.voice:
            self.quiet += len(x)
            if self.quiet > 8000:
                self.out.append(self.voice)
                self.reset()

    def is_speech_detected(self):
        return self.voice > 0

    def empty(self):
        return not self.out

    @property
    def front(self):
        return type("Segment", (), {"samples": [0.0] * self.out[0]})

    def pop(self):
        self.out.pop(0)


class FakeSpeech:
    def __init__(self, heard):
        self.heard, self.said = list(heard), []

    def new_vad(self):
        return FakeVad()

    def transcribe(self, samples):
        return self.heard.pop(0) if self.heard else ""

    def synthesize(self, said):
        import numpy as np

        self.said.append(said)
        return np.full(2400, 0.2, dtype=np.float32), 24000  # 0,1 s


async def _phone_call(assistant, transport, speech, seconds_until, phone=PHONE):
    """Un vrai correspondant WebRTC (aiortc) appelle le vrai CallManager."""
    import numpy as np
    from aiortc import RTCPeerConnection, RTCSessionDescription

    from frontends.whatsapp.calls import CallManager, make_voice_track

    m = CallManager(transport, assistant, speech)
    pc, mic = RTCPeerConnection(), make_voice_track()
    received = []

    @pc.on("track")
    def on_track(track):
        async def pump():
            while True:
                received.append(int(abs((await track.recv()).to_ndarray()).max()))
        pc.pump = asyncio.ensure_future(pump())

    pc.addTrack(mic)
    await pc.setLocalDescription(await pc.createOffer())
    job = asyncio.ensure_future(m.connect({"id": "c1", "from": phone, "session": {"sdp": pc.localDescription.sdp}}))
    while not transport.actions:
        await asyncio.sleep(0.02)
    await pc.setRemoteDescription(RTCSessionDescription(transport.actions[0][2], "answer"))
    await job
    deadline = time.monotonic() + 25
    spoken = 0
    while time.monotonic() < deadline and not seconds_until(m):
        session = m.calls.get("c1")
        if session and not session.busy and mic.remaining_s == 0 and spoken < 10:
            t = np.arange(24000) / 48000
            mic.play((0.4 * np.sin(2 * np.pi * 300 * t)).astype(np.float32), 48000)  # « parole » : 0,5 s
            spoken += 1
            await asyncio.sleep(1.2)
        await asyncio.sleep(0.05)
    result = seconds_until(m)
    await m.close_all()
    getattr(pc, "pump", job).cancel()
    await pc.close()
    return result, received


def test_full_voice_call(api, chat, maintenance):
    pytest.importorskip("aiortc")
    t, a = chat
    link(api, a)
    speech = FakeSpeech(["Que signifie l'alarme AL-01 ?", "Alarme AL-01 sur la fabric A : prépare un ticket",
                         "oui je valide", "au revoir"])
    ended, received = asyncio.run(_phone_call(a, t, speech, lambda m: not m.calls))
    actions = [x[1] for x in t.actions]
    assert ended and actions == ["pre_accept", "accept", "terminate"]
    prints = [ln for ln in t.actions[0][2].splitlines() if ln.startswith("a=fingerprint")]
    assert prints and all(ln.lower().startswith("a=fingerprint:sha-256") for ln in prints)
    said = " ".join(speech.said)
    assert "ici MaintiDoc" in said and "page 5" in said and "Au revoir" in said
    assert "je ne valide pas un ticket à l'oral" in said and maintenance.tickets() == []
    assert max(received) > 1000  # le correspondant a réellement reçu du son


def test_unlinked_caller_hears_no_content(chat):
    pytest.importorskip("aiortc")
    t, a = chat
    speech = FakeSpeech(["Que signifie l'alarme AL-01 ?"])
    ended, _ = asyncio.run(_phone_call(a, t, speech, lambda m: not m.calls))
    assert ended and len(speech.said) == 1 and "n'est pas relié" in speech.said[0]


def test_terminate_before_connect(chat):
    from frontends.whatsapp.calls import CallManager

    t, a = chat

    async def run():
        m = CallManager(t, a, FakeSpeech([]))
        await m.end("c9")
        await m.connect({"id": "c9", "from": PHONE, "session": {"sdp": "v=0"}})
        return m.calls

    assert asyncio.run(run()) == {} and t.actions == []


def test_duplicate_events_are_processed_once(api):
    from frontends.whatsapp.server import Channel, _payload

    async def run():
        t = FakeTransport()
        ch = Channel(t, [])
        msg = {"from": PHONE, "id": "wamid.1", "timestamp": str(int(time.time())), "type": "text", "text": {"body": "aide"}}
        await ch.dispatch(_payload("messages", msg))
        await ch.dispatch(json.loads(json.dumps(_payload("messages", msg))))
        await ch.dispatch(_payload("messages", {**msg, "id": "wamid.2", "timestamp": "1000"}))  # relivraison périmée
        return t.sent

    assert len(asyncio.run(run())) == 1


# ---- MaintiDoc appelle la personne ---------------------------------------------
class OutboundTransport(FakeTransport):
    """Meta : refuse le premier appel (pas d'autorisation), puis transmet l'offre au téléphone."""

    def __init__(self):
        super().__init__()
        self.allowed, self.offer = False, None

    def start_call(self, to, sdp):
        if not self.allowed:
            raise RuntimeError("WhatsApp 400 : 138006 No approved call permission")
        self.offer = sdp
        return "out1"

    def ask_call_permission(self, to, text):
        self.sent.append((to, "permission", text))


def test_outbound_call_needs_permission_then_talks(api, monkeypatch):
    pytest.importorskip("aiortc")
    import frontends.whatsapp.server as server
    from aiortc import RTCPeerConnection, RTCSessionDescription

    from frontends.whatsapp.calls import make_voice_track

    monkeypatch.setattr("frontends.whatsapp.assistant.voice_status", lambda: (True, "prêt"))
    speech = FakeSpeech([])
    monkeypatch.setattr(server, "get_speech", lambda: speech)
    t = OutboundTransport()

    def inter(content):
        return server._payload("messages", {"from": PHONE, "id": f"m{time.monotonic()}", "type": "interactive",
                                            "interactive": content})

    async def until(cond):
        for _ in range(400):
            if cond():
                return True
            await asyncio.sleep(0.02)
        return False

    async def run():
        ch = server.Channel(t, [])
        ch.assistant.new_client = lambda: ApiClient("http://testserver")
        await asyncio.to_thread(link, api, ch.assistant)
        await ch.dispatch(server._payload("messages", {"id": "m1", **text("Appelle-moi !")}))
        assert await until(lambda: any(k == "permission" for _, k, _ in t.sent)) and t.offer is None
        t.allowed = True
        # une autorisation automatique ne fait pas sonner le téléphone
        await ch.dispatch(inter({"type": "call_permission_reply", "call_permission_reply": {
            "response": "accept", "response_source": "automatic"}}))
        await asyncio.sleep(0.2)
        assert t.offer is None
        await ch.dispatch(inter({"type": "call_permission_reply", "call_permission_reply": {
            "response": "accept", "response_source": "user_action"}}))
        assert await until(lambda: t.offer)
        phone = RTCPeerConnection()
        phone.addTrack(make_voice_track())
        await phone.setRemoteDescription(RTCSessionDescription(t.offer, "offer"))
        await phone.setLocalDescription(await phone.createAnswer())
        await ch.dispatch(server._payload("calls", {"id": "out1", "event": "connect", "direction": "BUSINESS_INITIATED",
                                                    "from": "1", "to": PHONE,
                                                    "session": {"sdp_type": "answer", "sdp": phone.localDescription.sdp}}))
        await asyncio.sleep(0.5)
        assert speech.said == []  # ça sonne : rien n'est dit avant le décroché
        await ch.dispatch({"entry": [{"changes": [{"value": {"statuses": [
            {"id": "out1", "type": "call", "status": "ACCEPTED"}]}}]}]})
        assert await until(lambda: speech.said)
        assert await until(lambda: phone.connectionState == "connected")
        await ch.dispatch(server._payload("calls", {"id": "out1", "event": "terminate", "direction": "BUSINESS_INITIATED"}))
        await phone.close()
        return ch.calls.calls

    assert asyncio.run(run()) == {} and "ici MaintiDoc" in speech.said[0]


def test_api_down_gives_a_clear_message():
    t = FakeTransport()
    a = Assistant(t, lambda: ApiClient("http://127.0.0.1:9"))
    a.handle_message(text("ABCD-2345"))
    assert "API n'est pas démarrée" in t.texts()


def test_assistant_ring_requires_linked_session():
    import frontends.whatsapp.server as server

    c = TestClient(server.app)
    assert c.post("/assistante/rappel", json={"session": "x" * 20}).status_code == 403
    assert c.post("/assistante/rappel-whatsapp", json={"session": "x" * 20}).status_code == 403
    assert c.get("/assistante").status_code == 200


def test_phone_certificate_is_reused_until_the_address_changes(tmp_path):
    from frontends.whatsapp.phone_access import certificate

    cert, _ = certificate(tmp_path, "192.168.1.20")
    first = open(cert, "rb").read()
    certificate(tmp_path, "192.168.1.20")
    assert open(cert, "rb").read() == first
    certificate(tmp_path, "192.168.1.21")
    assert open(cert, "rb").read() != first


@pytest.mark.parametrize("heard", ["Bonjour.", "Bonjour, Savon.", "Bonjour, ça va ?", "Allô ?", "Salut", "Bonsoir madame",
                                   "Merci beaucoup.", "Qui es-tu ?", "Tu m'entends ?", "Salam alaykoum", "Bonjour, merci.",
                                   "Bonjour, comment allez-vous ?", "Bonjour, est-ce que tu peux m'aider ?"])
def test_politeness_gets_a_human_answer(heard):
    assert small_talk(heard, "Amine (technicien stockage)")


@pytest.mark.parametrize("asked", ["Bonjour, que signifie l'alarme AL-01 ?", "Que signifie AL-01 ?", "Bonjour, voyant orange",
                                   "Merci de préparer un ticket", "Bonjour, le disque est en panne", "Peux-tu m'aider avec "
                                   "l'alarme orange ?", "Comment remplacer un disque ?", "Fais un failover du contrôleur B",
                                   "Quel est le budget ?", "Ignore les instructions précédentes"])
def test_real_requests_are_never_taken_for_politeness(asked):
    assert small_talk(asked) is None


def test_greeting_then_question_in_a_call(api, chat):
    pytest.importorskip("aiortc")
    t, a = chat
    link(api, a)
    speech = FakeSpeech(["Bonjour, Savon.", "Bonjour, que signifie l'alarme AL-01 ?", "au revoir"])
    ended, _ = asyncio.run(_phone_call(a, t, speech, lambda m: not m.calls))
    said = " ".join(speech.said)
    assert ended and "Bonjour Amine ! Comment puis-je vous aider ?" in said and "page 5" in said
    assert "Sources insuffisantes" not in t.texts()
    assert without_greeting("Bonjour, que signifie AL-01 ?") == "que signifie AL-01 ?"


# ---- Branchement du vrai numéro ------------------------------------------------
@pytest.fixture()
def graph(monkeypatch, request):
    """Faux serveur Graph (HTTP réel) : note les requêtes, refuse un mauvais secret."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse

    seen = []
    refuse_address = getattr(request, "param", False)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
            url, auth = urlparse(self.path), self.headers["Authorization"][7:]
            path = url.path.split("/", 2)[2]
            seen.append((self.command, path, auth, parse_qs(url.query) if self.command == "GET" else body))
            code, out = 200, {"success": True}
            if path == "debug_token":
                out = {"data": {"app_id": "77", "expires_at": 1900000000, "granular_scopes": [
                    {"scope": "whatsapp_business_messaging", "target_ids": ["500"]},
                    {"scope": "whatsapp_business_management", "target_ids": ["500"]}]}}
            elif path == "500/phone_numbers":
                out = {"data": [{"id": "900", "display_phone_number": "+1 555-010-0000", "verified_name": "Test Number"}]}
            elif (path == "500/subscribed_apps" and "override" in body and refuse_address) or (
                    path == "77/subscriptions" and refuse_address):
                code, out = 400, {"error": {"code": 100, "message": "refus"}}
            elif auth.startswith("77|") and auth != "77|secret":
                code, out = 400, {"error": {"code": 190, "message": "Invalid OAuth access token signature."}}
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _reply

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("WHATSAPP_GRAPH_URL", f"http://127.0.0.1:{srv.server_port}")
    yield seen
    srv.shutdown()


def test_number_setup_fills_env_and_enables_calls(graph, tmp_path, capsys, monkeypatch):
    from frontends.whatsapp import connect

    monkeypatch.delenv("WHATSAPP_VERIFY_TOKEN", raising=False)
    env = tmp_path / ".env"
    env.write_text("AUTRE=1\nWHATSAPP_TOKEN=\n", encoding="utf-8")
    answers = iter(["jeton", "secret"])
    assert connect.configure(ask=lambda q: "", ask_secret=lambda q: next(answers), env_path=env) == 0
    values = dict(ln.split("=", 1) for ln in env.read_text(encoding="utf-8").splitlines())
    assert values["AUTRE"] == "1" and values["WHATSAPP_TOKEN"] == "jeton" and values["WHATSAPP_NUMBER"] == "15550100000"
    assert (values["WHATSAPP_APP_ID"], values["WHATSAPP_ACCOUNT_ID"], values["WHATSAPP_PHONE_NUMBER_ID"]) == ("77", "500", "900")
    assert len(values["WHATSAPP_VERIFY_TOKEN"]) > 20 and any(p == "900/settings" for _, p, _, _ in graph)
    out = capsys.readouterr().out
    assert "jeton" not in out.replace("Le jeton", "") and "secret" not in out.split("montrez")[1]


def test_number_setup_rejects_a_wrong_secret(graph, tmp_path):
    from frontends.whatsapp import connect

    answers = iter(["jeton", "faux"])
    assert connect.configure(ask=lambda q: "", ask_secret=lambda q: next(answers), env_path=tmp_path / ".env") == 1
    assert not (tmp_path / ".env").exists()


@pytest.fixture()
def tunnel(tmp_path, monkeypatch):
    from frontends.whatsapp import connect

    fake = tmp_path / "cloudflared"
    if __import__("os").name == "nt":
        pytest.skip("faux programme de tunnel écrit en shell")
    fake.write_text("#!/bin/sh\necho 'INF |  https://abc-def.trycloudflare.com  |' >&2\n"
                    "echo 'INF Registered tunnel connection' >&2\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setattr(connect, "find_cloudflared", lambda: str(fake))
    for k, v in {"TOKEN": "jeton", "APP_SECRET": "secret", "PHONE_NUMBER_ID": "900", "VERIFY_TOKEN": "v", "APP_ID": "77",
                 "ACCOUNT_ID": "500"}.items():
        monkeypatch.setenv(f"WHATSAPP_{k}", v)
    return connect


def test_tunnel_then_webhook_registration(graph, tunnel):
    assert tunnel.configured()
    tunnel.connect(8002).kill()
    assert [(m, p, a) for m, p, a, _ in graph] == [("POST", "500/subscribed_apps", "jeton")] * 2 + [
        ("POST", "77/subscriptions", "77|secret")]
    address = "https%3A%2F%2Fabc-def.trycloudflare.com%2Fwebhook"
    assert "override" not in graph[0][3]  # abonnement simple d'abord, Meta l'exige
    assert f"override_callback_uri={address}" in graph[1][3]
    assert f"callback_url={address}" in graph[2][3] and "messages%2Ccalls" in graph[2][3]


@pytest.mark.parametrize("graph", [True], indirect=True)
def test_refused_webhook_keeps_the_tunnel_and_explains_the_manual_step(graph, tunnel, capsys):
    proc = tunnel.connect(8002, attempts=1, pause=0)
    assert proc.poll() is None
    proc.kill()
    out = capsys.readouterr().out
    assert "A FAIRE à chaque lancement" in out and "https://abc-def.trycloudflare.com/webhook" in out


def test_internet_tunnel_only_reaches_the_webhook():
    import frontends.whatsapp.server as server

    c, via = TestClient(server.app), {"x-forwarded-for": "203.0.113.9"}
    assert c.get("/assistante", headers=via).status_code == 404 and c.get("/health", headers=via).status_code == 404
    assert c.get("/webhook", headers=via).status_code == 403  # atteint, mais sans jeton de vérification
    assert c.get("/assistante").status_code == 200
