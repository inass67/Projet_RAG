"""Conversation WhatsApp : liaison du compte, questions, photos, notes vocales, validation humaine des tickets.

Comme les autres interfaces, tout passe par l'API FastAPI avec le jeton de l'utilisateur : RBAC, quotas, audit, contrôle
documentaire et revérification MCP s'appliquent. Le numéro de téléphone seul ne donne AUCUN droit.
"""
from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from typing import Callable, Optional

from frontends.common import ApiClient, format_response, format_short
from frontends.whatsapp.cloud_api import Transport
from frontends.whatsapp.speech import decode_audio, encode_audio, get_speech, voice_status

log = logging.getLogger("maintidoc.whatsapp")
LINK_RE = re.compile(r"^\s*(?:/?(?:lier|link|code)\s+)?([A-Za-z2-9]{4})[\s-]?([A-Za-z2-9]{4})\s*$", re.I)
LINK_WORD_RE = re.compile(r"^\s*/?(?:lier|link|code)\b", re.I)
HELP = ("MaintiDoc — assistant documentaire de maintenance.\n\n"
        "• écrivez votre question ;\n• envoyez une photo, avec la question en légende ;\n"
        "• envoyez une note vocale ;\n• appelez ce numéro pour poser vos questions à l'oral ;\n"
        "• écrivez « appelle-moi » pour que MaintiDoc vous appelle.\n\n"
        "Commandes : « appel », « deconnexion », « aide ».\nMaintiDoc ne pilote aucun équipement.")
LINK_HELP = ("Votre numéro n'est pas encore relié à un compte MaintiDoc.\n\nDans l'application web : barre latérale → "
             "« Relier WhatsApp » → envoyez ici le code affiché (valable 5 minutes).\n"
             "N'envoyez jamais votre mot de passe dans WhatsApp.")
API_DOWN = ("MaintiDoc ne répond pas : l'API n'est pas démarrée. Double-cliquez sur LANCER.bat (ou « make tout »), "
            "puis réessayez.")
CALLBACK_RE = re.compile(r"^\W*(r?appelle[ -]moi|r?appelez[ -]moi)\W*$", re.I)
MAX_SPOKEN = 420
FIGURE_RE = re.compile(r"\b(figure|sch[ée]ma|image|photo|montre|dessin|FIG-?\d)", re.I)
OCR_MARK = "Texte lu dans l'image"


# ---- Politesses : réponse immédiate, sans recherche dans le manuel -----------------
_HELLO = r"(?:re)?bonjour|bonsoir|salut|coucou|hello|hey|all[oô]|salam(?:\s+al[aei]\w*)?"
HELLO_RE = re.compile(rf"^\W*(?:{_HELLO})\b(?:\W+(?:{_HELLO})\b)*\W*", re.I)
HOW_RE = re.compile(r"\b(ça va|ca va|comment (?:vas[- ]tu|allez[- ]vous|tu vas|vous allez))\b", re.I)
THANKS_RE = re.compile(r"^\W*(?:ok(?:ay)?\W+|d'accord\W+|super\W+|parfait\W+|très bien\W+)?merci\b", re.I)
WHO_RE = re.compile(r"\b(qui (?:es[- ]tu|êtes[- ]vous)|tu es qui|vous êtes qui|comment (?:tu t'appelles|t'appelles[- ]tu|"
                    r"vous appelez[- ]vous)|que (?:peux[- ]tu|pouvez[- ]vous) faire|tu peux (?:faire quoi|m'aider)|"
                    r"(?:peux[- ]tu|pouvez[- ]vous) m'aider)\b", re.I)
HEAR_RE = re.compile(r"\b(tu m'entends|vous m'entendez|m'entends[- ]tu|m'entendez[- ]vous)\b", re.I)
# un de ces mots, un chiffre ou une question : c'est une demande, pas une politesse
WORK_RE = re.compile(r"\d|\b(alarm|alert|voyant|led|disque|baie|contr[oô]leur|fabric|switch|ticket|code|panne|erreur|"
                     r"histori|incident|figure|port|c[aâ]ble|firmware|sauvegard|raid|san|proc[eé]dur|maintenan|remplac|"
                     r"failover|red[eé]marr|que|quoi|quel|quelle|quels|quelles|comment|pourquoi|combien|où|est-ce)", re.I)


def small_talk(text: str, name: str = "") -> Optional[str]:
    """Réponse à une salutation, un merci, « ça va ? », « qui es-tu ? » ; None si c'est une vraie demande.

    La reconnaissance vocale déforme parfois la fin (« Bonjour, Savon. ») : jusqu'à 4 mots sans rapport avec la
    maintenance après un « bonjour » restent une salutation.
    """
    hello = HELLO_RE.match(text)
    rest = text[hello.end():] if hello else text
    rest = re.sub(r"\best[- ]ce que\b", "", rest, flags=re.I)
    first = f" {name.split(' (')[0]}" if name else ""
    if re.search(r"\d", rest) or len(rest.split()) > 12:
        return None
    if HOW_RE.search(rest) and not WORK_RE.search(HOW_RE.sub("", rest)):
        return f"Bonjour{first} ! Je vais bien, merci. Quelle est votre question ?"
    if WHO_RE.search(rest) and not WORK_RE.search(WHO_RE.sub("", rest)):
        return ("Je suis l'assistante MaintiDoc. Je réponds à vos questions à partir du manuel de maintenance, je consulte "
                "l'historique et je prépare des tickets. Que voulez-vous savoir ?")
    if HEAR_RE.search(rest):
        return "Oui, je vous entends bien. Quelle est votre question ?"
    if THANKS_RE.match(rest) and not WORK_RE.search(rest):
        return "Avec plaisir. Avez-vous une autre question ?"
    if hello and len(rest.split()) <= 4 and not WORK_RE.search(rest):
        word = "Bonsoir" if re.match(r"\W*bonsoir", text, re.I) else "Bonjour"
        return f"{word}{first} ! Comment puis-je vous aider ?"
    return None


def without_greeting(text: str) -> str:
    """« Bonjour, que signifie AL-01 ? » -> « que signifie AL-01 ? » : la salutation ne gêne pas la recherche."""
    return HELLO_RE.sub("", text, count=1).strip() or text


class Seen:
    """Meta peut livrer un même événement plusieurs fois : chaque identifiant n'est traité qu'une fois."""

    def __init__(self, size: int = 2000) -> None:
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._size, self._lock = size, threading.Lock()

    def first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._ids:
                return False
            self._ids[key] = None
            if len(self._ids) > self._size:
                self._ids.popitem(last=False)
            return True


def _shorten(text: str, limit: int = MAX_SPOKEN) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = max(text.rfind(p, 0, limit) for p in (". ", " ; ", "! ", "? "))
    return text[: cut + 1] if cut > limit // 3 else text[: text.rfind(" ", 0, limit)] + "."


def spoken_answer(resp: dict) -> str:
    """Version COURTE d'une réponse, à dire à l'oral. Le détail et les sources complètes sont envoyés par écrit."""
    status = resp.get("status")
    if status == "awaiting_approval":
        d = resp.get("proposed_action") or {}
        return (f"J'ai préparé un brouillon de ticket : {d.get('title', '')}. Rien n'est encore créé. Je vous l'ai envoyé "
                "par écrit : relisez-le, puis touchez Approuver ou Rejeter dans la conversation.")
    if status == "ticket_created":
        return f"Le ticket {(resp.get('ticket') or {}).get('ticket_id', '')} est créé."
    if status == "ticket_rejected":
        return "D'accord, le ticket n'est pas créé."
    if resp.get("clarification_question"):
        return _shorten(resp["clarification_question"])
    if status in ("refused", "insufficient_sources", "error"):
        return _shorten(resp.get("answer") or "Je n'ai pas trouvé de source suffisante pour répondre.")
    if resp.get("summary"):
        source = resp.get("summary_source") or ""
        return resp["summary"] + (f" Source : {source}." if source else "")
    parts = []
    for h in [h for h in resp.get("history", []) if h.get("pertinent")][:2]:
        what = " : ".join(str(h[k]) for k in ("asset", "observation") if h.get(k))
        parts.append(f"Antécédent {h.get('ticket_id', '')} du {h.get('date', '')} : {what}.")
    main, _, details = (resp.get("answer") or "").partition("Sources détaillées")
    main = re.sub(r"^\**Réponse \(extraite du manuel\)\**\s*:\s*", "", main.strip())
    if OCR_MARK in main:  # le texte brut d'un schéma est illisible à l'oral : on prend le premier passage rédigé
        passages = (re.sub(r"^- (\([^)]*\)\s*)?", "", ln) for ln in details.splitlines() if ln.startswith("- "))
        main = "" if parts else next((x for x in passages if OCR_MARK not in x and "Légende" not in x), "")
        main = main.split(" — ")[-1]
    if main.startswith("|"):  # tableau : « AL-01, Orange, Chemin FC dégradé. AL-02, … » (sans la ligne d'en-tête)
        rows = [", ".join(c.strip() for c in row.strip(" |").split("|")) for row in main.split("| |")[1:]]
        main = ". ".join(rows)
    if main:
        parts.append(_shorten(re.sub(r"\[[SH]\d+\]", "", main)).rstrip(" ;.…") + ".")
        cite = next(iter(resp.get("citations") or []), None)
        parts.append(f"Source : page {cite['page']} du manuel." if cite else "")
    elif parts:
        parts.append("Source : historique des interventions.")
    if parts:
        parts.append("Le détail est dans la conversation.")
    return " ".join(p for p in parts if p) or "Je vous ai envoyé la réponse par écrit."


class Assistant:
    # textes et nom du canal : redéfinis par le bot Telegram
    bold = "*"
    short = False       # True : un court paragraphe ; la réponse complète est envoyée sur demande (« détails »)
    help_text, link_help, channel, account = HELP, LINK_HELP, "whatsapp", "Numéro relié"

    def __init__(self, transport: Transport, client_factory: Callable[[], ApiClient] = ApiClient) -> None:
        self.t, self.new_client = transport, client_factory
        self.sessions: dict[str, ApiClient] = {}
        self.names: dict[str, str] = {}
        self.last: dict[str, dict] = {}             # dernière réponse, pour « détails »
        self.pending: dict[str, dict] = {}          # clé aléatoire -> brouillon affiché à CE numéro
        self.link_failures: dict[str, list[float]] = {}
        self.on_decision: Optional[Callable[[str, dict], None]] = None  # informe l'appel en cours
        self.on_callback: Optional[Callable[[str], None]] = None        # la personne demande à être appelée
        self.users: dict[str, str] = {}             # numéro relié -> identifiant du compte

    # ---- Messages entrants ------------------------------------------------
    def handle_message(self, msg: dict) -> None:
        phone, kind = msg["from"], msg.get("type")
        try:
            self._route(phone, kind, msg)
        except OSError as exc:  # connexion refusée ou délai dépassé (requests.RequestException est une OSError)
            log.warning("API MaintiDoc injoignable : %s", exc.__class__.__name__)
            self._safe_send(phone, API_DOWN)
        except Exception as exc:  # jamais de contenu utilisateur dans les journaux
            log.warning("message %s non traité : %s", kind, exc.__class__.__name__)
            self._safe_send(phone, "Désolé, ce message n'a pas pu être traité. Réessayez dans un instant.")

    def _safe_send(self, phone: str, text: str) -> None:
        try:
            self.t.send_text(phone, text)
        except Exception as exc:
            log.warning("envoi impossible : %s", exc)

    def _route(self, phone: str, kind: Optional[str], msg: dict) -> None:
        if msg.get("id"):
            try:
                self.t.mark_read(msg["id"])  # « lu » + indicateur de saisie : confort, non bloquant
            except Exception:
                log.debug("accusé de lecture impossible")
        if kind == "interactive":
            content = msg.get("interactive") or {}
            if content.get("type") == "call_permission_reply":
                self._call_permission(phone, content.get("call_permission_reply") or {})
            else:
                self.decide(phone, (content.get("button_reply") or {}).get("id", ""))
        elif kind == "text":
            self._text(phone, (msg.get("text") or {}).get("body", "").strip())
        elif kind == "image":
            if self._linked(phone):
                image = msg["image"]
                self.answer(phone, image.get("caption") or "Que montre cette photo ?", self.t.download_media(image["id"]))
        elif kind == "audio":
            if self._linked(phone):
                self._voice_note(phone, msg["audio"]["id"])
        else:
            self.t.send_text(phone, "Je lis le texte, les photos et les notes vocales.\n\n" + self.help_text)

    def _linked(self, phone: str) -> bool:
        if phone not in self.sessions:
            self.t.send_text(phone, self.link_help)
            return False
        return True

    def _text(self, phone: str, body: str) -> None:
        word = body.lower().strip(" /!.")
        m = LINK_RE.match(body)
        # un code est reconnu seulement si le numéro n'est pas relié, ou s'il est précédé de « lier »
        if m and (phone not in self.sessions or LINK_WORD_RE.match(body)):
            self._link(phone, m[1] + m[2])
        elif not self._linked(phone):
            return
        elif word in ("aide", "help", "start", "menu"):
            self.t.send_text(phone, self.help_text)
        elif word in ("appel", "appeler", "appel vocal"):
            self.t.send_call_button(phone, "Appelez MaintiDoc et posez votre question à l'oral. Les sources et les tickets "
                                           "à valider arrivent ici, par écrit.")
        elif self.short and word in ("détails", "details", "détail", "detail", "sources"):
            resp = self.last.get(phone)
            if resp is None:
                self.t.send_text(phone, "Posez d'abord une question.")
            else:
                self.t.send_text(phone, format_response(resp, markdown=False).replace("**", self.bold))
                self._send_figure(phone, resp)
        elif CALLBACK_RE.match(body):
            self.callback(phone)
        elif word in ("deconnexion", "déconnexion", "logout"):
            c = self.sessions.pop(phone)
            self.names.pop(phone, None)
            self.last.pop(phone, None)
            self.users.pop(phone, None)
            self.pending = {k: v for k, v in self.pending.items() if v["phone"] != phone}
            c.logout()
            self.t.send_text(phone, "Vous êtes déconnecté de MaintiDoc.")
        elif body:
            polite = small_talk(body, self.names.get(phone, ""))
            if polite:
                self.t.send_text(phone, polite)
            else:
                self.answer(phone, without_greeting(body))

    def _link(self, phone: str, code: str) -> None:
        self._open(phone, lambda c: c.login_with_code(code, self.channel),
                   "Code invalide ou expiré. Demandez un nouveau code dans l'application web.")

    def _open(self, phone: str, login: Callable[[ApiClient], dict], refused: str) -> None:
        recent = [t for t in self.link_failures.get(phone, []) if time.time() - t < 900]
        if len(recent) >= 5:
            self.t.send_text(phone, "Trop d'essais. Réessayez dans 15 minutes.")
            return
        c = self.new_client()
        try:
            data = login(c)
        except RuntimeError:
            self.link_failures[phone] = [*recent, time.time()]
            self.t.send_text(phone, refused)
            return
        self.link_failures.pop(phone, None)
        self.sessions[phone], self.names[phone] = c, data["user"].get("name", "")
        self.users[phone] = data["user"]["user_id"]
        self.t.send_text(phone, f"{self.account} : {data['user'].get('name')} ({data['user']['role']}).\n\n"
                                f"{self.help_text}")

    # ---- MaintiDoc appelle la personne ---------------------------------------
    def callback(self, phone: str) -> None:
        if not (self.on_callback and voice_status()[0]):
            self.t.send_text(phone, "Les appels ne sont pas activés sur ce serveur. Écrivez votre question ici.")
            return
        self.on_callback(phone)

    def _call_permission(self, phone: str, reply: dict) -> None:
        """« Autoriser » touché après une demande d'appel : on appelle. Une autorisation automatique ne déclenche rien."""
        if reply.get("response_source") == "automatic" or phone not in self.sessions:
            return
        if reply.get("response") == "accept":
            self.callback(phone)
        else:
            self.t.send_text(phone, "D'accord, je ne vous appellerai pas. Vous pouvez toujours m'appeler ou m'écrire.")

    def _voice_note(self, phone: str, media_id: str) -> None:
        ok, why = voice_status()
        if not ok:
            log.warning("note vocale ignorée : %s", why)
            self.t.send_text(phone, "Les messages vocaux ne sont pas activés sur ce serveur. Écrivez votre question.")
            return
        speech = get_speech()
        text = speech.transcribe(decode_audio(self.t.download_media(media_id)))
        if not text:
            self.t.send_text(phone, "Je n'ai pas compris l'enregistrement. Réessayez ou écrivez votre question.")
            return
        self.t.send_text(phone, f"🎤 J'ai compris : « {text} »")
        said = small_talk(text, self.names.get(phone, ""))
        if said:
            self.t.send_text(phone, said)
        else:
            resp = self.answer(phone, without_greeting(text))
            said = spoken_answer(resp) if resp else None
        if said:
            samples, rate = speech.synthesize(said)
            self.t.send_voice(phone, encode_audio(samples, rate, "ogg"))

    # ---- Question -> réponse -----------------------------------------------
    def answer(self, phone: str, question: str, photo: Optional[bytes] = None) -> Optional[dict]:
        """Interroge l'API, envoie la réponse complète par écrit et renvoie la réponse (utilisée aussi par l'appel)."""
        c = self.sessions[phone]
        try:
            resp = c.ask(question, photo)
        except RuntimeError as exc:
            if str(exc).startswith("401"):  # jeton expiré (1 h) ou révoqué
                self.sessions.pop(phone, None)
                self.t.send_text(phone, "Votre session a expiré.\n\n" + self.link_help)
            else:
                self.t.send_text(phone, f"Erreur : {exc}")
            return None
        except OSError:
            self.t.send_text(phone, API_DOWN)
            return None
        self.present(phone, resp, question)
        return resp

    def present(self, phone: str, resp: dict, question: str = "") -> None:
        if self.short:
            self.last[phone] = resp
            self.t.send_text(phone, format_short(resp))
        else:
            self.t.send_text(phone, format_response(resp, markdown=False).replace("**", self.bold))
        if not self.short or FIGURE_RE.search(question):
            self._send_figure(phone, resp)
        draft = resp.get("proposed_action") if resp.get("status") == "awaiting_approval" else None
        if draft:
            key = secrets.token_urlsafe(12)
            self.pending[key] = {"phone": phone, "thread_id": resp["thread_id"], "content_hash": draft["content_hash"]}
            self.t.send_buttons(phone, f"Créer ce ticket ? « {draft['title'][:200]} »\nVous approuvez le contenu exact "
                                       "affiché ci-dessus.", [(f"ok:{key}", "Approuver"), (f"no:{key}", "Rejeter")])

    def _send_figure(self, phone: str, resp: dict) -> None:
        cited = {c["element_id"] for c in resp.get("citations", [])}
        fig = next((s for s in resp.get("sources", []) if s.get("type") == "figure" and s["element_id"] in cited), None)
        if fig is None or resp.get("status") != "answered":
            return
        try:  # contrôle d'accès à l'ouverture, côté API
            self.t.send_image(phone, self.sessions[phone].figure(fig["element_id"]),
                              f"{fig['document_id']} p.{fig['page']} — {fig.get('label') or ''}")
        except Exception as exc:
            log.info("figure non envoyée : %s", exc.__class__.__name__)

    # ---- Validation humaine -------------------------------------------------
    def decide(self, phone: str, button_id: str) -> None:
        action, _, key = button_id.partition(":")
        p = self.pending.get(key)
        if action not in ("ok", "no") or p is None or p["phone"] != phone or phone not in self.sessions:
            self.t.send_text(phone, "Cette validation n'est plus disponible.")
            return
        self.pending.pop(key, None)
        try:
            resp = self.sessions[phone].decide(p["thread_id"], "approve" if action == "ok" else "reject",
                                               content_hash=p["content_hash"])
        except RuntimeError as exc:
            self.t.send_text(phone, f"Erreur : {exc}")
            return
        self.t.send_text(phone, format_response(resp, markdown=False).replace("**", self.bold))
        if self.on_decision:
            self.on_decision(phone, resp)
