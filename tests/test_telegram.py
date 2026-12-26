"""Étiquette 7 — bot Telegram : liaison, questions, photo, message vocal, ticket, jeton. Seul Telegram est remplacé."""
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

pytest.importorskip("fastapi")

from frontends import telegram_bot as tg  # noqa: E402
from frontends.common import ApiClient  # noqa: E402
from tests.test_whatsapp import FakeSpeech, api  # noqa: E402, F401

TOKEN = "123456789:" + "A" * 35


@pytest.fixture()
def telegram(monkeypatch):
    """Faux serveur Telegram, avec les mêmes réponses JSON."""
    class Fake:
        sent, updates, files, conflict = [], [], {}, 0

    fake = Fake()
    fake.sent, fake.updates, fake.files = [], [], {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["content-length"]))
            method = self.path.rsplit("/", 1)[1]
            form = None
            if "urlencoded" in self.headers.get("content-type", ""):
                from urllib.parse import parse_qsl
                form = dict(parse_qsl(body.decode()))
            code, out = 200, True
            if TOKEN not in self.path:
                code = 401
            elif method == "getMe":
                out = {"username": "maintidoc_test_bot"}
            elif method == "getUpdates":
                if fake.conflict:
                    fake.conflict, code = fake.conflict - 1, 409
                else:
                    out = [u for u in fake.updates if u["update_id"] >= int(form["offset"])]
                    if not out:
                        time.sleep(0.05)
            elif method == "getFile":
                out = {"file_path": form["file_id"], "file_size": len(fake.files[form["file_id"]])}
            else:
                fake.sent.append((method, form if form is not None else body))
            self._send(code, json.dumps({"ok": code == 200, "result": out, "error_code": code, "description": "refus"}).encode())

        def do_GET(self):
            self._send(200, fake.files[self.path.rsplit("/", 1)[1]])

        def _send(self, code, data):
            self.send_response(code)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TELEGRAM_API_URL", f"http://127.0.0.1:{srv.server_port}")
    fake.texts = lambda: "\n".join(f.get("text", "") for m, f in fake.sent if m == "sendMessage")
    yield fake
    srv.shutdown()


@pytest.fixture()
def bot(api, telegram):  # noqa: F811
    return tg.TelegramBot(TOKEN, lambda: ApiClient("http://test"))


def message(chat=42, kind="private", **content):
    return {"update_id": 1, "message": {"message_id": 7, "date": time.time(), "chat": {"id": chat, "type": kind}, **content}}


def login(bot, api, chat=42):  # noqa: F811
    web = ApiClient("http://test")
    web.login("tech.amine", "Amine-Demo-2026")
    bot.handle(message(chat, text=f"/start {web.create_link_code()['code'].replace('-', '')}"))


def test_nothing_without_account_and_never_in_a_group(bot, telegram):
    bot.handle(message(kind="group", text="Que signifie AL-01 ?"))
    assert telegram.sent == []
    bot.handle(message(text="Que signifie AL-01 ?"))
    assert "Relier Telegram" in telegram.texts() and "Chemin" not in telegram.texts()


def test_qr_code_links_then_question_photo_and_politeness(bot, api, telegram, maintenance):  # noqa: F811
    from PIL import Image

    login(bot, api)
    assert "Conversation reliée : Amine" in telegram.texts() and "WhatsApp" not in telegram.texts()
    bot.handle(message(text="Bonjour"))
    assert "Bonjour Amine" in telegram.texts()
    telegram.sent.clear()
    bot.handle(message(text="Que signifie l'alarme AL-01 ?"))
    said = telegram.texts()
    assert "chemin FC dégradé" in said and "Source : manuel, page 5" in said
    assert len(said) < 260 and "extracti" not in said and "[S1]" not in said and "**" not in said
    assert not any(m == "sendPhoto" for m, _ in telegram.sent)
    bot.handle(message(text="/details"))
    assert "Sources détaillées" in telegram.texts() and "**" not in telegram.texts()
    telegram.sent.clear()
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, "JPEG")
    telegram.files["p1"] = buf.getvalue()
    bot.handle(message(photo=[{"file_id": "p0"}, {"file_id": "p1"}], caption="Que signifie l'alarme AL-02 ?"))
    assert "AL-02" in telegram.texts()


def test_opening_the_call_tab_keeps_the_qr_code_valid(api):  # noqa: F811
    token = api.login("tech.amine", "Amine-Demo-2026")["access_token"]
    codes = [api.create_link_code(token)["code"] for _ in range(5)]
    assert api.login_with_code(codes[1], "telegram")["user"]
    with pytest.raises(Exception, match="invalide"):
        api.login_with_code(codes[0], "telegram")   # quatre codes au plus


def test_password_login_is_deleted_from_the_chat(bot, api, telegram):  # noqa: F811
    bot.handle(message(text="/login tech.amine faux"))
    assert telegram.sent[0][0] == "deleteMessage" and "Connexion refusée" in telegram.texts()
    bot.handle(message(text="/login tech.amine Amine-Demo-2026"))
    assert "Conversation reliée" in telegram.texts()


def test_ticket_only_by_the_button_of_the_same_chat(bot, api, telegram, maintenance):  # noqa: F811
    login(bot, api)
    bot.handle(message(text="Alarme AL-01 sur la fabric A : consulte l'historique et prépare un ticket."))
    keyboard = next(json.loads(f["reply_markup"]) for m, f in telegram.sent if "reply_markup" in f)
    assert "Titre : Alerte AL-01" in telegram.texts() and "Description : Demande" in telegram.texts()
    approve = keyboard["inline_keyboard"][0][0]
    assert approve["text"] == "Approuver" and len(approve["callback_data"]) <= 64

    def press(chat):
        bot.handle({"update_id": 2, "callback_query": {"id": "q", "data": approve["callback_data"], "message": {
            "message_id": 8, "chat": {"id": chat, "type": "private"}}}})
    press(43)
    assert "créé (approuvé" not in telegram.texts()
    press(42)
    assert "créé (approuvé" in telegram.texts()


def test_voice_message_gets_a_spoken_answer(bot, api, telegram, monkeypatch):  # noqa: F811
    import frontends.whatsapp.assistant as a

    speech = FakeSpeech(["Que signifie l'alarme AL-01 ?"])
    monkeypatch.setattr(a, "voice_status", lambda: (True, "prêt"))
    monkeypatch.setattr(a, "get_speech", lambda: speech)
    monkeypatch.setattr(a, "decode_audio", lambda data: data)
    monkeypatch.setattr(a, "encode_audio", lambda *args: b"OggS")
    telegram.files["v1"] = b"son"
    login(bot, api)
    bot.handle(message(voice={"file_id": "v1"}))
    assert "J'ai compris" in telegram.texts() and "Source : manuel" in telegram.texts()
    assert "chemin FC dégradé" in speech.said[-1] and len(speech.said[-1]) < 260
    assert any(m == "sendVoice" and b"OggS" in body for m, body in telegram.sent)


def test_polling_survives_a_conflict_and_stops_on_a_bad_token(bot, telegram):
    telegram.conflict = 1
    telegram.updates.append(message(text="/start"))
    bot._stop.wait = lambda s=None: time.sleep(0.01)
    t = threading.Thread(target=bot.run, daemon=True)
    t.start()
    for _ in range(100):
        if telegram.texts():
            break
        time.sleep(0.05)
    bot.stop()
    t.join(5)
    assert telegram.texts().count("pas encore reliée") == 1 and bot.state == "prêt" and bot.username
    bad = tg.TelegramBot("1:x")
    bad.run()
    assert "refusé" in bad.state


def test_token_is_found_in_the_clipboard_checked_and_never_shown(telegram, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    env = tmp_path / ".env"
    env.write_text("AUTRE=1\n", encoding="utf-8")
    wrong = "987654321:" + "B" * 35
    copies = iter(["", "bonjour", f"token:\n{wrong}\n", f"Use this token:\n{TOKEN}\nKeep it safe"])
    try:
        assert tg.configure(read=lambda: next(copies), pause=0, env_path=env) == 0
        assert f"TELEGRAM_BOT_TOKEN={TOKEN}" in env.read_text(encoding="utf-8") and "AUTRE=1" in env.read_text(encoding="utf-8")
        out = capsys.readouterr().out
        assert TOKEN not in out and wrong not in out and "maintidoc_test_bot" in out
    finally:
        tg.os.environ.pop("TELEGRAM_BOT_TOKEN", None)


def test_errors_never_contain_the_token(monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_URL", "http://127.0.0.1:9")
    with pytest.raises(tg.TelegramError) as e:
        tg.TelegramApi(TOKEN).call("getMe")
    assert TOKEN not in str(e.value) and e.value.__cause__ is None


@pytest.mark.parametrize("question,expected", [
    ("Quelles sont les alarmes ?", "5 alarmes"), ("Le voyant est orange, quelle est la cause ?", "Quel code d'alarme"),
    ("Le disque B03 a-t-il un antécédent ?", "INC-117 du 2 octobre 2026"), ("Que signifie MPIO ?", "chemins multiples"),
    ("Quelle est la procédure DIAG-FC-01 ?", "il faut identifier le serveur"), ("C'est quoi un SAN ?", "baie de stockage"),
    ("Quels sont les derniers incidents ?", "INC-130"), ("Que signifie l'alarme AL-99 ?", "n'apparaît dans aucun document")])
def test_short_paragraph_answers_the_question(api, question, expected):  # noqa: F811
    r = api.ask(api.login("tech.amine", "Amine-Demo-2026")["access_token"], question)
    assert expected in r.summary and len(r.summary) <= 481 and "\n" not in r.summary and "[S" not in r.summary
