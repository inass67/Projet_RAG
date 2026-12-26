"""État partagé du graphe LangGraph (Étape 3 : « état et transitions »).

Chaque nœud lit l'état et renvoie UNIQUEMENT les champs qu'il modifie. LangGraph fusionne,
et sauvegarde l'état après chaque nœud (checkpointer) : on peut ainsi INTERROMPRE le graphe
pour la validation humaine, puis le reprendre exactement où il s'était arrêté.
Les listes « trace » et « warnings » s'accumulent (réducteur operator.add).
"""
from __future__ import annotations

import operator
import time
from typing import Annotated, Any, Optional, TypedDict


class AgentState(TypedDict, total=False):
    # --- entrée
    request_id: str
    thread_id: str
    user: dict                      # {"user_id", "role", "groups"} — identité VÉRIFIÉE
    question: str
    photo: Optional[bytes]
    visual_query: str               # mots-clés visuels facultatifs (recherche CLIP dans l'index image)
    # --- analyse de la demande
    intent: dict                    # wants_ticket, wants_history, dangerous, asks_diagnosis
    plan: list[str]                 # stratégie outillée : outils choisis et pourquoi
    equipment_id: Optional[str]
    equipment_type: Optional[str]   # SAN | SWITCH-FC : filtre la recherche sur la bonne famille d'équipement
    component: Optional[str]
    alarm_codes: list[str]
    photo_ocr: str
    visual: Optional[dict]
    clarification: Optional[str]    # question de clarification à poser
    # --- recherche / historique
    query: str
    hits: list[dict]                # SearchHit sérialisés
    retrieval_notes: list[str]
    history: list[dict]
    open_tickets: list[dict]
    # --- génération / vérification
    draft: dict                     # {answer, uncertainties, mode}
    citation_report: dict
    feedback: str
    evidence_verdict: Optional[dict]
    # --- ticket
    ticket_draft: Optional[dict]
    approval: Optional[dict]
    ticket: Optional[dict]
    # --- contrôle
    status: str
    route: str                      # aiguillage choisi par le dernier nœud (retry, continue, reapprove...)
    llm_calls: int
    mcp_calls: int
    loops: int
    clock: dict                     # {"start": t, "elapsed_before": s} — l'attente humaine n'est pas comptée
    trace: Annotated[list[str], operator.add]
    warnings: Annotated[list[str], operator.add]
    response: dict
    security: dict                  # Étape 5 : événements de sécurité (injection détectée, contrôle de sortie...)


def initial_state(request_id: str, thread_id: str, user: dict, question: str, photo: Optional[bytes],
                  visual_query: str = "") -> AgentState:
    return AgentState(
        request_id=request_id, thread_id=thread_id, user=user, question=question, photo=photo,
        visual_query=(visual_query or "")[:200],
        intent={}, plan=[], alarm_codes=[], photo_ocr="", visual=None, clarification=None,
        hits=[], retrieval_notes=[], history=[], open_tickets=[], draft={}, citation_report={},
        feedback="", evidence_verdict=None, ticket_draft=None, approval=None, ticket=None,
        status="running", route="", llm_calls=0, mcp_calls=0, loops=0,
        clock={"start": time.time(), "elapsed_before": 0.0}, trace=[], warnings=[], security={},
    )


def elapsed(state: AgentState) -> float:
    c = state.get("clock") or {"start": time.time(), "elapsed_before": 0.0}
    return c["elapsed_before"] + (time.time() - c["start"])


def budget(state: AgentState, settings) -> dict[str, Any]:
    return {
        "llm_calls": f"{state.get('llm_calls', 0)}/{settings.max_llm_calls}",
        "mcp_calls": f"{state.get('mcp_calls', 0)}/{settings.max_mcp_calls}",
        "retrieval_loops": f"{state.get('loops', 0)}/{settings.max_retrieval_loops}",
        "seconds": f"{elapsed(state):.1f}/{settings.max_seconds:.0f}",
    }
