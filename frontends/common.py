"""Code partagé des interfaces (Streamlit, Gradio, Telegram, Discord, WhatsApp) — Étape 7.

Toutes les interfaces passent par l'API FastAPI (jamais d'accès direct à la base ou aux documents) :
l'authentification, le RBAC, les quotas, l'audit et le contrôle d'accès documentaire s'appliquent donc à
TOUS les canaux de la même manière.
"""
from __future__ import annotations

import os
from typing import Any, Optional

import requests

API_URL = os.environ.get("MAINTIDOC_API_URL", "http://127.0.0.1:8000")
TIMEOUT = float(os.environ.get("MAINTIDOC_CLIENT_TIMEOUT_S", "120"))

STATUS_LABELS = {
    "answered": "✅ Réponse sourcée",
    "needs_clarification": "❓ Précision nécessaire",
    "insufficient_sources": "📭 Sources insuffisantes",
    "awaiting_approval": "📝 Brouillon de ticket — validation requise",
    "ticket_created": "🎫 Ticket créé",
    "ticket_rejected": "🚫 Ticket non créé",
    "refused": "⛔ Demande refusée",
    "error": "⚠️ Erreur",
}


class ApiClient:
    def __init__(self, base_url: str = API_URL, token: Optional[str] = None) -> None:
        self.base, self.token = base_url.rstrip("/"), token

    def _h(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _check(self, r: requests.Response) -> Any:
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text
            raise RuntimeError(f"{r.status_code} : {detail}")
        return r.json() if r.content and "json" in r.headers.get("content-type", "") else r.content

    def login(self, username: str, password: str) -> dict:
        data = self._check(requests.post(f"{self.base}/auth/login", json={"username": username, "password": password},
                                         timeout=TIMEOUT))
        self.token = data["access_token"]
        return data

    def create_link_code(self) -> dict:
        return self._check(requests.post(f"{self.base}/auth/link-code", headers=self._h(), timeout=TIMEOUT))

    def login_with_code(self, code: str, channel: str = "whatsapp") -> dict:
        data = self._check(requests.post(f"{self.base}/auth/link", json={"code": code, "channel": channel},
                                         timeout=TIMEOUT))
        self.token = data["access_token"]
        return data

    def logout(self) -> None:
        if self.token:
            requests.post(f"{self.base}/auth/logout", headers=self._h(), timeout=TIMEOUT)
            self.token = None

    def me(self) -> dict:
        return self._check(requests.get(f"{self.base}/auth/me", headers=self._h(), timeout=TIMEOUT))

    def ask(self, question: str, photo: Optional[bytes] = None, thread_id: Optional[str] = None,
            visual_query: str = "") -> dict:
        files = {"photo": ("photo.png", photo, "image/png")} if photo else None
        data = {"question": question, **({"thread_id": thread_id} if thread_id else {}),
                **({"visual_query": visual_query} if visual_query else {})}
        return self._check(requests.post(f"{self.base}/ask", data=data, files=files, headers=self._h(),
                                         timeout=TIMEOUT))

    def decide(self, thread_id: str, action: str, content_hash: Optional[str] = None,
               title: Optional[str] = None, description: Optional[str] = None) -> dict:
        body = {"action": action, "content_hash": content_hash, "title": title, "description": description}
        return self._check(requests.post(f"{self.base}/threads/{thread_id}/decision", json=body, headers=self._h(),
                                         timeout=TIMEOUT))

    def figure(self, element_id: str) -> bytes:
        return self._check(requests.get(f"{self.base}/elements/{element_id}/image", headers=self._h(),
                                        timeout=TIMEOUT))

    def audit(self, limit: int = 100) -> list[dict]:
        return self._check(requests.get(f"{self.base}/audit", params={"limit": limit}, headers=self._h(),
                                        timeout=TIMEOUT))

    def upload_document(self, filename: str, data: bytes) -> dict:
        r = requests.post(f"{self.base}/documents/upload", headers=self._h(),
                          files={"file": (filename, data, "application/pdf")}, timeout=600)
        return self._check(r)

    def my_documents(self) -> list[dict]:
        return self._check(requests.get(f"{self.base}/documents/mine", headers=self._h(), timeout=30))

    def remove_document(self, document_id: str) -> bool:
        r = requests.delete(f"{self.base}/documents/mine/{document_id}", headers=self._h(), timeout=600)
        return self._check(r)["removed"]

    def demo_inventory(self) -> dict:
        return self._check(requests.get(f"{self.base}/demo/inventory", headers=self._h(), timeout=60))

    def demo_search(self, query: str, photo: Optional[bytes] = None, flags: Optional[dict] = None) -> dict:
        import json

        files = {"photo": ("photo.png", photo, "image/png")} if photo else None
        r = requests.post(f"{self.base}/demo/search", headers=self._h(), files=files,
                          data={"query": query, "flags": json.dumps(flags or {})}, timeout=120)
        return self._check(r)

    def demo_mcp(self, tool: str, equipment_id: str) -> dict:
        return self._check(requests.get(f"{self.base}/demo/mcp/{tool}", params={"equipment_id": equipment_id},
                                        headers=self._h(), timeout=60))

    def demo_mcp_journal(self) -> dict:
        return self._check(requests.get(f"{self.base}/demo/mcp-journal", headers=self._h(), timeout=30))

    def demo_securite(self, texte: str) -> dict:
        return self._check(requests.post(f"{self.base}/demo/securite", data={"texte": texte}, headers=self._h(),
                                         timeout=60))

    def demo_plateforme(self) -> dict:
        return self._check(requests.get(f"{self.base}/demo/plateforme", headers=self._h(), timeout=30))

    def health(self) -> dict:
        return self._check(requests.get(f"{self.base}/health", timeout=10))


def split_text(text: str, limit: int) -> list[str]:
    """Découpe un message trop long sans rien perdre : on approuve un ticket sur son contenu EXACT, donc complet."""
    parts, rest = [], text
    while len(rest) > limit:
        cut = max(rest.rfind("\n", 0, limit), rest.rfind(" ", 0, limit))
        cut = cut if cut > limit // 2 else limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip()
    return [*parts, rest] if rest else parts


def format_citations(resp: dict) -> list[str]:
    seen, out = set(), []
    for c in resp.get("citations", []):
        key = (c["document_id"], c["page"], c.get("label"))
        if key not in seen:
            seen.add(key)
            where = "Historique MCP" if c["document_id"].startswith("MCP:") else f"{c['document_id']} p.{c['page']}"
            out.append(f"{where} — {c.get('label') or c['element_id']}")
    return out


def format_short(resp: dict) -> str:
    """Réponse courte : un paragraphe et sa source. Un brouillon de ticket reste affiché en entier : on approuve son contenu."""
    text = resp.get("clarification_question") or resp.get("summary") or resp.get("answer") or \
        STATUS_LABELS.get(resp.get("status"), "")
    if resp.get("summary_source") and not resp.get("clarification_question"):
        text += f"\n\n📖 Source : {resp['summary_source']}"
    draft = resp.get("proposed_action") if resp.get("status") == "awaiting_approval" else None
    if draft:
        text += f"\n\n📝 Brouillon de ticket ({draft.get('equipment_id', '')})\nTitre : {draft['title']}\n" \
                f"Description : {draft['description']}"
    return text


def format_response(resp: dict, markdown: bool = True) -> str:
    """Texte d'une réponse pour une messagerie (Telegram / Discord)."""
    b = "**" if markdown else ""
    lines = [f"{b}{STATUS_LABELS.get(resp.get('status'), resp.get('status'))}{b}"]
    if resp.get("answer"):
        lines.append(resp["answer"])
    if resp.get("clarification_question"):
        lines.append(f"❓ {resp['clarification_question']}")
    cites = format_citations(resp)
    if cites:
        lines.append(f"{b}Sources{b} :\n" + "\n".join(f"• {c}" for c in cites))
    if resp.get("uncertainties"):
        lines.append(f"{b}Incertitudes{b} :\n" + "\n".join(f"• {u}" for u in resp["uncertainties"][:4]))
    draft = resp.get("proposed_action") if resp.get("status") == "awaiting_approval" else None
    if draft:
        lines.append(f"{b}Brouillon de ticket{b} ({draft.get('equipment_id', '')}) :\n"
                     f"Titre : {draft['title']}\nDescription : {draft['description']}\n"
                     "Vérifiez le contenu EXACT puis approuver ou rejeter.")
    if resp.get("ticket"):
        t = resp["ticket"]
        lines.append(f"Ticket {t.get('ticket_id')} créé (approuvé par {t.get('approved_by')}).")
    for w in resp.get("warnings", [])[:3]:
        lines.append(f"⚠️ {w}")
    return "\n\n".join(lines)
