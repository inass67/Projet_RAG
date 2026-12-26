"""Construction du graphe LangGraph (Étape 3).

                 ┌──────────────┐  refus / entrée invalide
   START ──► check_access ───────────────────────────────────────────────┐
                 │ ok                                                     │
                 ▼                                                        │
          analyze_request  (intention, entités, OCR + VLM, stratégie)     │
                 ▼                                                        │
            retrieve ◄──────────────┐  boucle contrôlée (max 2)          │
                 ▼                   │                                    │
          consult_history (MCP)      │                                    │
                 ▼                   │                                    │
             generate                │                                    │
                 ▼                   │                                    │
              verify ────── retry ───┘                                    │
                 │ continue                                               │
     ┌───────────┴─────────────┐                                          │
     │ ticket demandé           │ sinon (réponse / clarification / refus) │
     ▼                          ▼                                         ▼
 draft_ticket ──► prepare_approval ──► await_approval ⟲ (modification = nouvelle validation)
                                           │ approuvé            │ rejeté
                                           ▼                     ▼
                                      create_ticket (MCP) ──► finalize ──► END

Le checkpointer sauvegarde l'état après chaque nœud : await_approval peut interrompre le graphe
pendant des minutes (validation humaine), puis le reprendre exactement au même point.
"""
from __future__ import annotations

from .compat import END, START, InMemorySaver, StateGraph, postgres_checkpointer, sqlite_checkpointer
from .nodes import AgentNodes
from .state import AgentState


def _after_access(state: AgentState) -> str:
    return "finalize" if state.get("status") in ("refused", "needs_clarification") else "analyze_request"


def _after_verify(state: AgentState) -> str:
    if state.get("route") == "retry":
        return "retrieve"
    if state.get("status") in ("refused", "insufficient_sources") or state.get("clarification"):
        return "finalize"
    if any(p.startswith("brouillon_ticket") for p in state.get("plan", [])):
        return "draft_ticket"
    return "finalize"


def _after_draft(state: AgentState) -> str:
    return "prepare_approval" if state.get("ticket_draft") else "finalize"


def _after_approval(state: AgentState) -> str:
    return {"reapprove": "prepare_approval", "create": "create_ticket"}.get(state.get("route", ""), "finalize")


def make_checkpointer(settings):
    """Étape 7 : checkpointer persistant (MAINTIDOC_CHECKPOINTER = memory | sqlite | postgres).

    Avec sqlite/postgres, un ticket en attente de validation humaine survit au redémarrage de l'API."""
    kind = getattr(settings, "checkpointer", "memory")
    if kind == "sqlite":
        return sqlite_checkpointer(settings.checkpoint_db_path)
    if kind == "postgres":
        return postgres_checkpointer(settings.pg_dsn)
    return InMemorySaver()


def build_graph(nodes: AgentNodes, checkpointer=None):

    g = StateGraph(AgentState)
    g.add_node("check_access", nodes.check_access)
    g.add_node("analyze_request", nodes.analyze_request)
    g.add_node("retrieve", nodes.retrieve)
    g.add_node("consult_history", nodes.consult_history)
    g.add_node("generate", nodes.generate)
    g.add_node("verify", nodes.verify)
    g.add_node("draft_ticket", nodes.draft_ticket)
    g.add_node("prepare_approval", nodes.prepare_approval)
    g.add_node("await_approval", nodes.await_approval)
    g.add_node("create_ticket", nodes.create_ticket)
    g.add_node("finalize", nodes.finalize)

    g.add_edge(START, "check_access")
    g.add_conditional_edges("check_access", _after_access, ["analyze_request", "finalize"])
    g.add_edge("analyze_request", "retrieve")
    g.add_edge("retrieve", "consult_history")
    g.add_edge("consult_history", "generate")
    g.add_edge("generate", "verify")
    g.add_conditional_edges("verify", _after_verify, ["retrieve", "draft_ticket", "finalize"])
    g.add_conditional_edges("draft_ticket", _after_draft, ["prepare_approval", "finalize"])
    g.add_edge("prepare_approval", "await_approval")
    g.add_conditional_edges("await_approval", _after_approval, ["prepare_approval", "create_ticket", "finalize"])
    g.add_edge("create_ticket", "finalize")
    g.add_edge("finalize", END)

    if checkpointer is None:
        checkpointer = make_checkpointer(nodes.s)
    return g.compile(checkpointer=checkpointer)


def mermaid(graph) -> str:
    """Diagramme du graphe (à coller dans le rapport / la soutenance)."""
    return graph.get_graph().draw_mermaid()
