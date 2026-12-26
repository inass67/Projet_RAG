"""Interface Gradio de MaintiDoc (étiquette 7) — passe par l'API FastAPI, comme les autres interfaces.

Prérequis : pip install -r requirements-bots.txt ; API lancée (make api). Lancement : python -m frontends.gradio_app
Connexion, question + photo, réponse sourcée avec schéma cité, validation humaine du ticket (contenu exact).
"""
from __future__ import annotations

import io
import os
import threading
import time
import uuid

import gradio as gr
from PIL import Image

from frontends.common import API_URL, ApiClient, format_response

SESSION_TTL_S = 3600
_sessions: dict[str, tuple[float, ApiClient]] = {}   # clé de session -> client ; le jeton JWT ne va jamais au navigateur
_lock = threading.Lock()
EXAMPLES = ["Que signifie l'alarme AL-01 et quelle procédure suivre ?",
            "Le disque B03 a-t-il un antécédent dans l'historique ?",
            "Alarme AL-01 sur la fabric A : consulte l'historique et prépare un ticket."]


def _client(key: str) -> ApiClient | None:
    with _lock:
        for k in [k for k, (t, _) in _sessions.items() if time.time() - t > SESSION_TTL_S]:
            _sessions.pop(k)
        return _sessions.get(key or "", (0, None))[1]


def _views(logged: bool):
    return gr.update(visible=not logged), gr.update(visible=logged)


def login(username: str, password: str):
    c = ApiClient(API_URL)
    try:
        data = c.login(username.strip(), password)
    except Exception as exc:  # refus de l'API, ou API non lancée
        raise gr.Error(f"Connexion impossible : {exc}" if isinstance(exc, RuntimeError)
                       else "L'API MaintiDoc ne répond pas : lancez-la (make api).") from None
    key = uuid.uuid4().hex
    with _lock:
        _sessions[key] = (time.time(), c)
    user = data["user"]
    return key, "", f"Connecté : **{user.get('name')}** · rôle `{user['role']}`", *_views(True)


def logout(key: str):
    c = _client(key)
    with _lock:
        _sessions.pop(key, None)
    if c:
        c.logout()
    return "", None, [], None, "", *_views(False), gr.update(visible=False)


def _figure(c: ApiClient, resp: dict):
    cited = {x["element_id"] for x in resp.get("citations", [])}
    for s in resp.get("sources", []):
        if s.get("type") == "figure" and s["element_id"] in cited:
            try:
                return Image.open(io.BytesIO(c.figure(s["element_id"])))  # accès revérifié par l'API à l'ouverture
            except RuntimeError:
                return None
    return None


def _call(key: str, fn):
    c = _client(key)
    if c is None:
        raise gr.Error("Session expirée : reconnectez-vous.")
    try:
        return c, fn(c)
    except RuntimeError as exc:
        raise gr.Error(str(exc)) from None


def ask(key: str, question: str, photo, chat: list):
    if not (question or "").strip():
        raise gr.Error("Saisissez une question.")
    data = None
    if photo is not None:
        buf = io.BytesIO()
        photo.convert("RGB").save(buf, format="PNG")
        data = buf.getvalue()
    c, resp = _call(key, lambda c: c.ask(question.strip(), data))
    draft = resp.get("proposed_action") if resp["status"] == "awaiting_approval" else None
    chat = [*chat, {"role": "user", "content": question.strip() + (" (photo jointe)" if data else "")},
            {"role": "assistant", "content": format_response(resp)}]
    pending = {"thread_id": resp["thread_id"], "content_hash": draft["content_hash"]} if draft else None
    return chat, "", None, _figure(c, resp), pending, gr.update(visible=bool(draft))


def decide(key: str, pending: dict | None, chat: list, action: str):
    if not pending:
        raise gr.Error("Aucun ticket à valider.")
    _, resp = _call(key, lambda c: c.decide(pending["thread_id"], action, content_hash=pending["content_hash"]))
    return [*chat, {"role": "assistant", "content": format_response(resp)}], None, gr.update(visible=False)


def build() -> gr.Blocks:
    with gr.Blocks(title="MaintiDoc") as ui:
        key, pending = gr.State(""), gr.State(None)
        gr.Markdown("# MaintiDoc\nAssistant documentaire de maintenance : réponses sourcées, historique et tickets validés "
                    "par un humain.")
        with gr.Column(visible=True) as login_box:
            user = gr.Textbox(label="Identifiant", placeholder="tech.amine")
            pwd = gr.Textbox(label="Mot de passe", type="password")
            enter = gr.Button("Se connecter", variant="primary")
        with gr.Column(visible=False) as main_box:
            with gr.Row():
                who = gr.Markdown()
                leave = gr.Button("Se déconnecter", scale=0)
            with gr.Row():
                with gr.Column(scale=3):
                    chat = gr.Chatbot(label="Conversation", height=460)
                    with gr.Row(visible=False) as approval:
                        ok = gr.Button("Approuver ce contenu", variant="primary")
                        no = gr.Button("Rejeter", variant="stop")
                    question = gr.Textbox(label="Question", placeholder="Que signifie le code AL-01 ?", lines=2)
                    send = gr.Button("Interroger MaintiDoc", variant="primary")
                    gr.Examples(EXAMPLES, inputs=question, label="Exemples")
                with gr.Column(scale=2):
                    photo = gr.Image(label="Photo du panneau (facultatif)", type="pil", height=220)
                    figure = gr.Image(label="Schéma cité", interactive=False)
        views = [login_box, main_box]
        gr.on([enter.click, pwd.submit], login, [user, pwd], [key, pwd, who, *views], api_visibility="private")
        gr.on([send.click, question.submit], ask, [key, question, photo, chat],
              [chat, question, photo, figure, pending, approval], api_visibility="private")
        ok.click(lambda k, p, c: decide(k, p, c, "approve"), [key, pending, chat], [chat, pending, approval],
                 api_visibility="private")
        no.click(lambda k, p, c: decide(k, p, c, "reject"), [key, pending, chat], [chat, pending, approval],
                 api_visibility="private")
        leave.click(logout, key, [key, pending, chat, figure, who, *views, approval], api_visibility="private")
    return ui


def main() -> None:
    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
    build().launch(server_name=os.environ.get("GRADIO_HOST", "127.0.0.1"), server_port=int(os.environ.get("GRADIO_PORT", "7860")),
                   share=False)


if __name__ == "__main__":
    main()
