"""Logique de l'API (Étapes 5 et 7), indépendante du framework web : testable sans serveur.

FastAPI (api/main.py) ne fait que transformer HTTP <-> appels de cette classe. Chaque opération :
  1. authentifie (JWT) et vérifie la PERMISSION RBAC ;
  2. applique les QUOTAS par utilisateur ;
  3. appelle l'agent / le service ;
  4. JOURNALISE l'événement (métadonnées uniquement) et met à jour les MÉTRIQUES.
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Optional

from ..agent.service import AgentService
from ..config import Settings
from ..ingestion.pipeline import load_all_elements
from ..observability.metrics import METRICS, record_response
from ..schemas import AgentResponse, Element
from ..security import acl, users
from ..security.audit import AuditLogger
from ..security.quotas import QuotaExceeded, QuotaManager
from ..security.secrets import check_secrets
from ..security.tokens import TokenError


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


class Backend:
    def __init__(self, settings: Settings, agent: Optional[AgentService] = None) -> None:
        self.settings = settings
        self.startup_warnings = check_secrets()  # production : lève une erreur si un secret manque
        self.agent = agent or AgentService.create(settings)
        self.audit = AuditLogger(settings.audit_log_path, settings.log_content, settings.log_retention_days)
        self.audit.purge_old()  # durée de conservation appliquée au démarrage
        self.quotas = QuotaManager(settings.quota_per_minute, settings.quota_per_day, settings.gpu_seconds_per_day)
        self._elements: Optional[dict[str, Element]] = None
        METRICS.set_info(version=settings.app_version, **{k: str(v) for k, v in self.agent.nodes.versions().items()
                                                          if k in ("model", "reranker", "vector_backend", "graph")},
                         prompt=settings.prompt_version)

    # ------------------------------------------------------------------ #
    def user(self, token: str, permission: Optional[str] = None) -> dict:
        try:
            u = users.authenticate(self.settings, token)
        except TokenError as exc:
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="jeton")
            self.audit.log("access_denied", outcome="refusé", reason=f"jeton : {exc}")
            raise ApiError(401, f"Jeton invalide : {exc}") from None
        if permission and not users.can(u, permission):
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="role")
            self.audit.log("access_denied", user=u, outcome="refusé", reason=f"permission {permission}")
            raise ApiError(403, f"Permission « {permission} » refusée au rôle « {u['role']} »")
        return u

    def login(self, username: str, password: str) -> dict:
        try:
            token = users.login(self.settings, username, password)
        except users.AuthError as exc:
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="connexion")
            self.audit.log("login", outcome="refusé", attempted_user=username[:40], reason=str(exc))
            raise ApiError(401, str(exc)) from None
        u = users.authenticate(self.settings, token)
        self.audit.log("login", user=u)
        return {"access_token": token, "token_type": "bearer", "expires_in": self.settings.jwt_ttl_s,
                "user": {**(users.user_profile(u["user_id"]) or {}), "permissions": users.permissions_of(u)}}

    def create_link_code(self, token: str) -> dict:
        """Code à usage unique pour relier un numéro WhatsApp au compte connecté (étiquette 7)."""
        from ..security.link_codes import TTL_S

        u = self.user(token, "ask")
        code = users.link_codes(self.settings).create(u["user_id"])
        self.audit.log("link_code_created", user=u)  # le code lui-même n'est jamais journalisé
        return {"code": code, "expires_in": TTL_S}

    def login_with_code(self, code: str, channel: str = "whatsapp") -> dict:
        try:
            token = users.login_with_code(self.settings, code)
        except users.AuthError as exc:
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="liaison")
            self.audit.log("link_channel", outcome="refusé", channel=channel[:20], reason=str(exc))
            raise ApiError(401, str(exc)) from None
        u = users.authenticate(self.settings, token)
        self.audit.log("link_channel", user=u, channel=channel[:20])
        return {"access_token": token, "token_type": "bearer", "expires_in": self.settings.jwt_ttl_s,
                "user": {**(users.user_profile(u["user_id"]) or {}), "permissions": users.permissions_of(u)}}

    def logout(self, token: str) -> None:
        u = self.user(token)
        users.logout(self.settings, token)
        self.audit.log("logout", user=u)

    def me(self, token: str) -> dict:
        u = self.user(token)
        return {**(users.user_profile(u["user_id"]) or {}), "permissions": users.permissions_of(u),
                "quotas": self.quotas.usage(u["user_id"])}

    # ------------------------------------------------------------------ #
    def ask(self, token: str, question: str, photo: Optional[bytes] = None,
            thread_id: Optional[str] = None, visual_query: str = "") -> AgentResponse:
        u = self.user(token, "ask")
        try:
            self.quotas.check(u["user_id"])
        except QuotaExceeded as exc:
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="quota")
            self.audit.log("quota_exceeded", user=u, outcome="refusé", reason=str(exc))
            raise ApiError(429, str(exc)) from None
        request_id = uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        r = self.agent.ask(token, question, photo, thread_id, visual_query)
        dt = time.perf_counter() - t0
        llm_calls = int(str(r.budgets.get("llm_calls", "0/0")).split("/")[0]) if r.budgets else 0
        if llm_calls:
            self.quotas.add_gpu_seconds(u["user_id"], dt)
            METRICS.inc("maintidoc_model_seconds_total", dt, help_="Temps de calcul modèle (s)")
        record_response("ask", r, dt)
        self.audit.log("ask", user=u, request_id=request_id, question=question, answer=r.answer, status=r.status,
                       latency_ms=round(dt * 1000, 1), has_photo=bool(photo),
                       documents=sorted({c.document_id for c in r.citations}),
                       n_citations=len(r.citations), budgets=r.budgets, security=r.security or None,
                       thread_id=r.thread_id)
        if r.security:
            self.audit.log("injection_detected", user=u, request_id=request_id, outcome="neutralisé",
                           detail=r.security)
        return r

    def decide(self, token: str, thread_id: str, action: str, content_hash: Optional[str] = None,
               title: Optional[str] = None, description: Optional[str] = None) -> AgentResponse:
        u = self.user(token, "create_ticket")
        t0 = time.perf_counter()
        r = self.agent.decide(token, thread_id, action, content_hash, title, description)
        dt = time.perf_counter() - t0
        record_response("decision", r, dt)
        self.audit.log("decision", user=u, action=action, status=r.status, thread_id=thread_id,
                       ticket_id=(r.ticket or {}).get("ticket_id"), latency_ms=round(dt * 1000, 1))
        return r

    # ------------------------------------------------------------------ #
    # Contrôle d'accès à l'OUVERTURE des documents et des figures (sujet §4.2)
    # ------------------------------------------------------------------ #
    def elements(self) -> dict[str, Element]:
        if self._elements is None:
            _, els = load_all_elements(self.settings.processed_dir)
            self._elements = {e.element_id: e for e in els}
        return self._elements

    def element(self, token: str, element_id: str) -> Element:
        u = self.user(token, "view_documents")
        e = self.elements().get(element_id)
        if e is None or e.role == "evaluation" or not acl.can_view(u, e):
            # même réponse « introuvable » si l'élément existe mais est interdit : on ne révèle pas son existence
            METRICS.inc("maintidoc_access_denied_total", help_="Refus d'accès", reason="document")
            self.audit.log("document_access", user=u, outcome="refusé", element_id=element_id[:80])
            raise ApiError(404, "Élément introuvable")
        self.audit.log("document_access", user=u, element_id=element_id, document_id=e.document_id)
        return e

    def figure_bytes(self, token: str, element_id: str) -> bytes:
        """Image d'une figure citée (contrôle d'accès) : cache local, sinon stockage de fichiers (data/files)."""
        from ..stores.file_store import create_file_store, restore_image

        e = self.element(token, element_id)
        if e.element_type != "figure" or not e.image_path:
            raise ApiError(404, "Aucune image pour cet élément")
        try:
            return restore_image(create_file_store(self.settings), e)
        except Exception:
            raise ApiError(404, "Image indisponible") from None

    def figure_path(self, token: str, element_id: str) -> Path:
        e = self.element(token, element_id)
        if e.element_type != "figure" or not e.image_path or not Path(e.image_path).exists():
            raise ApiError(404, "Aucune image pour cet élément")
        return Path(e.image_path)

    def page(self, token: str, document_id: str, page: int) -> list[dict]:
        u = self.user(token, "view_documents")
        items = [e for e in self.elements().values() if e.document_id == document_id and e.page == page
                 and e.role != "evaluation" and acl.can_view(u, e)]
        if not items:
            raise ApiError(404, "Page introuvable")
        self.audit.log("document_access", user=u, document_id=document_id, page=page)
        return [{"element_id": e.element_id, "label": e.label, "type": e.element_type, "text": e.body(),
                 "has_image": bool(e.image_path)} for e in items]

    # ------------------------------------------------------------------ #
    def audit_entries(self, token: str, limit: int = 200, event: Optional[str] = None) -> list[dict]:
        self.user(token, "view_audit")
        return self.audit.entries(limit, event)

    def metrics_text(self, token: Optional[str], scrape_token: Optional[str]) -> str:
        expected = self.settings_scrape_token()
        if not (expected and scrape_token == expected):
            self.user(token or "", "view_metrics")
        return METRICS.render()

    def settings_scrape_token(self) -> str:
        import os

        return os.environ.get("MAINTIDOC_METRICS_TOKEN", "")

    def ingest(self, token: str, force: bool = False) -> dict:
        u = self.user(token, "ingest_documents")
        from ..indexing.sync import sync_corpus

        report = sync_corpus(self.settings, force=force)
        self.agent.retriever.refresh_lexical()
        self._elements = None
        self.audit.log("ingest", user=u, documents=sorted(report["documents"]))
        return report

    # ---- PDF importés par l'utilisateur (le manuel du professeur reste le document par défaut) ----
    def upload_document(self, token: str, filename: str, data: bytes) -> dict:
        u = self.user(token, "upload_documents")
        from ..indexing.sync import sync_corpus
        from ..ingestion.uploads import UploadError, save_upload

        try:
            meta = save_upload(self.settings, u["user_id"], filename, data)
        except UploadError as exc:
            self.audit.log("upload_document", user=u, outcome="refusé", reason=str(exc))
            raise ApiError(400, str(exc)) from None
        report = sync_corpus(self.settings, store=self.agent.retriever.store)
        self.agent.retriever.reload_after_sync()
        self._elements = None
        doc = report["documents"].get(meta["document_id"], {})
        self.audit.log("upload_document", user=u, documents=[meta["document_id"]], pages=meta.get("pages"))
        return {"document_id": meta["document_id"], "filename": meta["filename"], "pages": meta.get("pages"),
                "warnings": doc.get("warnings", []) if isinstance(doc, dict) else []}

    def my_documents(self, token: str) -> list[dict]:
        u = self.user(token, "upload_documents")
        from ..ingestion.uploads import list_uploads

        return [{k: m[k] for k in ("document_id", "filename", "pages")} for m in list_uploads(self.settings, u["user_id"])]

    def remove_document(self, token: str, document_id: str) -> bool:
        u = self.user(token, "upload_documents")
        from ..indexing.sync import sync_corpus
        from ..ingestion.uploads import remove_upload

        if not remove_upload(self.settings, u["user_id"], document_id):
            return False
        sync_corpus(self.settings, store=self.agent.retriever.store, prune=True)
        self.agent.retriever.reload_after_sync()
        self._elements = None
        self.audit.log("remove_document", user=u, documents=[document_id])
        return True

    # ---- Démonstration des étiquettes (État actuel → 4) : vrais composants, mêmes contrôles d'accès ----
    def demo_inventory(self, token: str) -> dict:
        from . import demo

        return demo.inventory(self, self.user(token, "view_documents"))

    def demo_search(self, token: str, query: str, photo: Optional[bytes] = None, flags: Optional[dict] = None) -> dict:
        from . import demo

        u = self.user(token, "ask")
        if not query.strip():
            raise ApiError(400, "Question vide")
        return demo.explain_search(self, u, query[:500], photo, flags or {})

    def demo_mcp(self, token: str, tool: str, equipment_id: str) -> dict:
        from . import demo

        perm = {"get_equipment_history": "read_history", "get_open_tickets": "read_tickets"}.get(tool)
        if perm is None:
            raise ApiError(400, "Outil en lecture seule attendu (create_ticket exige la validation humaine)")
        self.user(token, perm)
        try:
            return demo.mcp_call(self, token, tool, equipment_id[:60])
        except Exception as exc:  # refus du serveur MCP (droits, équipement inconnu…)
            raise ApiError(403, f"Refus du serveur MCP : {exc}") from None

    def demo_mcp_journal(self, token: str) -> dict:
        from . import demo

        return demo.mcp_journal(self, self.user(token, "read_tickets"))

    def demo_securite(self, token: str, text: str) -> dict:
        from . import demo

        return demo.security_checks(self, token, self.user(token, "view_documents"), text[:500])

    def demo_plateforme(self, token: str) -> dict:
        from . import demo

        self.user(token, "view_documents")
        return demo.platform_status(self)

    def health(self) -> dict:
        d = self.agent.retriever.describe()
        return {"status": "ok", "version": self.settings.app_version, "environment": self.settings.environment,
                "retrieval": d, "llm": self.agent.llm.model, "llm_available": self.agent.llm.available(refresh=True),
                "default_documents": sorted(p.name for p in self.settings.raw_dir.glob("*.pdf")),
                "mcp_transport": self.settings.mcp_transport, "checkpointer": self.settings.checkpointer,
                "warnings": self.startup_warnings}
