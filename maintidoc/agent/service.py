"""Service agent : point d'entrée unique pour Streamlit, FastAPI, le CLI et les tests.

    svc = AgentService.create()
    r = svc.ask(token, "Voici une photo... prépare un ticket", photo)   # -> AgentResponse
    if r.status == "awaiting_approval":
        r = svc.decide(token, r.thread_id, "approve", content_hash=r.proposed_action["content_hash"])

L'identité est vérifiée ICI (jeton signé) avant d'entrer dans le graphe ; le jeton est transmis
aux outils MCP via la configuration d'exécution (il n'est pas stocké dans l'état du graphe).
"""
from __future__ import annotations

import uuid
from typing import Callable, Optional

from ..config import Settings, get_settings
from ..generation.ollama_client import OllamaClient
from ..mcp_server.client import make_tools_client
from ..mcp_server.service import MaintenanceService
from ..retrieval.retriever import HybridRetriever
from ..schemas import AgentResponse
from ..security.tokens import TokenError
from ..security.users import authenticate
from .graph import build_graph
from .llm import StructuredLLM
from .nodes import AgentNodes
from .state import budget, initial_state


class AgentService:
    def __init__(self, settings: Settings, retriever: HybridRetriever, llm: StructuredLLM,
                 tools_factory: Callable[[str, str], object]) -> None:
        self.settings = settings
        self.retriever = retriever
        self.llm = llm
        self.nodes = AgentNodes(settings, retriever, llm, tools_factory)
        self.graph = build_graph(self.nodes)

    @classmethod
    def create(cls, settings: Optional[Settings] = None, retriever: Optional[HybridRetriever] = None,
               maintenance: Optional[MaintenanceService] = None, llm: Optional[StructuredLLM] = None) -> "AgentService":
        settings = settings or get_settings()
        retriever = retriever or HybridRetriever.load(settings)
        llm = llm or StructuredLLM(OllamaClient(settings.ollama_url, settings.ollama_model, settings.ollama_timeout_s),
                                   settings.prompts_dir, settings.temperature, settings.num_ctx,
                                   settings.max_output_tokens)

        def tools_factory(token: str, request_id: str):
            return make_tools_client(settings, token, request_id, service=maintenance)

        return cls(settings, retriever, llm, tools_factory)

    # ------------------------------------------------------------------ #
    def _invoke(self, inp, config: dict, token: str) -> None:
        """Exécute le graphe ; l'identité est aussi placée dans une variable de contexte (lue par les nœuds MCP si
        la version de LangGraph ne leur transmet pas `config`)."""
        from .context import CURRENT_IDENTITY

        reset = CURRENT_IDENTITY.set(token)
        try:
            self.graph.invoke(inp, config)
        finally:
            CURRENT_IDENTITY.reset(reset)

    def _config(self, thread_id: str, token: str) -> dict:
        return {"configurable": {"thread_id": thread_id, "identity_token": token}, "recursion_limit": 40}

    def _response(self, thread_id: str, config: dict) -> AgentResponse:
        snap = self.graph.get_state(config)
        values = snap.values
        interrupts = [i for t in (snap.tasks or []) for i in (getattr(t, "interrupts", None) or [])]
        if interrupts:  # le graphe attend la validation humaine
            payload = interrupts[0].value
            summary, summary_source = self.nodes.summary(values, values.get("draft", {}).get("answer", ""))
            return AgentResponse(
                status="awaiting_approval", summary=summary, summary_source=summary_source,
                answer=values.get("draft", {}).get("answer", ""),
                citations=values.get("citation_report", {}).get("valid", []),
                uncertainties=values.get("draft", {}).get("uncertainties", []),
                proposed_action=payload["draft"],
                history=values.get("history", []), open_tickets=values.get("open_tickets", []),
                thread_id=thread_id, trace=values.get("trace", []), budgets=budget(values, self.settings),
                versions=self.nodes.versions(), warnings=list(dict.fromkeys(values.get("warnings", []))))
        return AgentResponse(**values["response"])

    def ask(self, identity_token: str, question: str, photo: Optional[bytes] = None,
            thread_id: Optional[str] = None, visual_query: str = "") -> AgentResponse:
        try:
            user = authenticate(self.settings, identity_token)
        except TokenError as exc:
            return AgentResponse(status="refused", answer=f"Accès refusé : identité invalide ({exc}).")
        thread_id = thread_id or uuid.uuid4().hex
        config = self._config(thread_id, identity_token)
        state = initial_state(uuid.uuid4().hex[:12], thread_id, user, question, photo, visual_query)
        self._invoke(state, config, identity_token)
        return self._response(thread_id, config)

    def decide(self, identity_token: str, thread_id: str, action: str, content_hash: Optional[str] = None,
               title: Optional[str] = None, description: Optional[str] = None) -> AgentResponse:
        """action = "approve" | "reject" | "edit". Seul l'utilisateur authentifié peut décider."""
        from .compat import Command

        try:
            user = authenticate(self.settings, identity_token)
        except TokenError as exc:
            return AgentResponse(status="refused", answer=f"Accès refusé : identité invalide ({exc}).", thread_id=thread_id)
        config = self._config(thread_id, identity_token)
        snap = self.graph.get_state(config)
        if not snap.next:
            return AgentResponse(status="error", answer="Aucune validation en attente pour cette conversation.",
                                 thread_id=thread_id)
        decision = {"action": action, "approver_id": user["user_id"], "content_hash": content_hash}
        if action == "edit":
            decision.update(title=title, description=description)
        self._invoke(Command(resume=decision), config, identity_token)
        return self._response(thread_id, config)

    def graph_mermaid(self) -> str:
        return self.graph.get_graph().draw_mermaid()
