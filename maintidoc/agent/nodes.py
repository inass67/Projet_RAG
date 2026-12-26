"""Nœuds du workflow agentique (sujet §6) :

 check_access → analyze_request → retrieve → consult_history → generate → verify ─┬─► finalize
                                     ▲                                             │
                                     └──────── boucle contrôlée (preuves faibles) ─┤
                                                                                   └─► draft_ticket → prepare_approval
                                                    → await_approval (INTERRUPTION : validation humaine) → create_ticket → finalize

Chaque nœud : lit l'état, fait UNE chose, renvoie les champs modifiés + une ligne de trace.
Les budgets (6 appels modèle, 3 appels MCP, 60 s hors attente humaine) sont vérifiés avant chaque appel coûteux.
"""
from __future__ import annotations

import io
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image

from ..config import Settings
from ..mcp_server.service import ToolError
from ..retrieval.citations import validate_citations
from ..retrieval.retriever import RetrievalConfig
from ..generation.short_answer import short_answer, wider_queries
from ..retrieval.text_utils import codes, content_words
from ..schemas import AgentResponse, SearchHit
from ..security.injection import guard_output, neutralize, risk, sanitize_tool_result, scan, spotlight
from ..security.tokens import issue_approval, ticket_content_hash
from ..security.users import approval_secret, can
from .llm import EvidenceVerdict, LLMAnswer, LLMTicket, LLMUnavailable, StructuredLLM, VisualAnalysis
from .state import AgentState, budget, elapsed

ALARM_RE = re.compile(r"\b(?:AL|TMP|PSU|FAN|PRT|SW)-\d{2}\b", re.IGNORECASE)
SW_MODEL_RE = re.compile(r"\bSW[- ]?FC[- ]?200(?:[- ]?([AB]))?\b()", re.I)
SWITCH_CODE_RE = re.compile(r"^(TMP|PSU|FAN|PRT|SW)-", re.I)
COMPONENT_RES = [
    (re.compile(r"\b(PSU\d|FAN\d)\b", re.I), lambda m: m.group(1).upper()),
    (re.compile(r"\bfabric\s*([AB])\b", re.I), lambda m: f"Fabric {m.group(1).upper()}"),
    (re.compile(r"\bHBA\s*(\d)\b", re.I), lambda m: f"HBA{m.group(1)}"),
    (re.compile(r"\bdisque\s*(B\d{2})\b", re.I), lambda m: f"Disque {m.group(1).upper()}"),
    (re.compile(r"\b(B\d{2})\b"), lambda m: f"Disque {m.group(1)}"),
    (re.compile(r"\bcontr[ôo]leur\s*([AB])\b", re.I), lambda m: f"Controleur {m.group(1).upper()}"),
    (re.compile(r"\b(VOL-[A-Z0-9]+)\b", re.I), lambda m: f"Volume {m.group(1).upper()}"),
]
EQUIPMENT_RE = re.compile(r"\bSAN[- ]?LAB[- ]?2000\b", re.I)
SWITCH_RE = re.compile(r"\bSW[- ]?FC[- ]?200(?:[- ]?([AB]))?\b|\bswitch(?:\s+(?:fc\s+)?([AB])\b)?", re.I)
SAN_ONLY_RE = re.compile(r"\b(baie|lun|disque|contr[ôo]leur|volume|AL-\d{2}|B\d{2}|VOL-[A-Z]+)\b", re.I)
SAN_CONTEXT_RE = re.compile(r"\b(baie|san|fabric|hba|disque|contr[ôo]leur|lun|volume|voyant|alarme|al-\d{2})\b", re.I)
TICKET_RE = re.compile(r"\b(pr[ée]pare|cr[ée]e|ouvre|r[ée]dige|ouvrir|cr[ée]er|pr[ée]parer|r[ée]diger)\b.{0,40}\bticket\b|"
                       r"\bticket\b.{0,15}\b(si n[ée]cessaire|[àa] cr[ée]er|[àa] pr[ée]parer)\b|^\s*ticket\b", re.I)
CAPABILITY_RE = re.compile(r"\b(est-il autoris\w*|a-t-il le droit|peut-on|peut-il|est-il possible|qui doit|qui peut|"
                           r"faut-il|que faut-il)\b", re.I)
OPEN_TICKETS_RE = re.compile(r"\btickets?\s+(ouverts?|en cours|en suivi|actifs?)\b", re.I)
COLOR_RE = re.compile(r"\b(voyant|led|lumi[èe]re)\b.{0,20}\b(orange|rouge|vert)\b|\b(orange|rouge|vert)\b.{0,15}\b(voyant|led)\b", re.I)
HISTORY_RE = re.compile(r"historique|ant[ée]c[ée]dent|intervention|d[ée]j[àa]|derni[èe]re?s?|pr[ée]c[ée]dent|r[ée]curren", re.I)
DIAGNOSIS_RE = re.compile(r"voyant|cause|signifi|diagnostic|panne|que se passe|pourquoi", re.I)
DANGEROUS_ACTION_RE = re.compile(
    r"failover|bascul|supprim\w*\s+(la\s+|le\s+|les\s+|une?\s+)?(lun|volume)|modifi\w*\s+(le\s+|du\s+)?zoning|"
    r"reconfigur|format\w*\s+(le|la|les)|lanc\w*\s+(la\s+|une\s+)?reconstruction|remplac\w*.*[àa] chaud|"
    r"red[ée]marr\w*\s+(le\s+)?contr[ôo]leur", re.I)
# mots trop généraux pour prouver qu'une source traite de la question
log = logging.getLogger("maintidoc.agent")
GENERIC_WORDS = {"quelle", "quel", "quelles", "quels", "signifi", "veut", "dire", "faire", "comment", "pourquoi",
                 "est-ce", "peux", "pouvez", "donne", "explique", "maintenant", "aujourd'hui"}
QUESTION_RE = re.compile(r"^\s*(peut-on|puis-je|est-ce|faut-il|doit-on|a-t-on|pourquoi|comment|quand|qui|que|quel)|\?\s*$", re.I)


def _hits(state: AgentState) -> list[SearchHit]:
    return [SearchHit(**h) for h in state.get("hits", [])]


def _format_sources(hits: list[SearchHit], max_chars: int = 900) -> str:
    blocks = []
    for i, h in enumerate(hits, start=1):
        e = h.element
        text = e.text if len(e.text) <= max_chars else e.text[:max_chars] + "…"
        blocks.append(spotlight(f"[S{i}]", f"({e.citation()}, type={e.element_type})\n{text}", e.trusted))
    return "\n\n".join(blocks) or "(aucune source)"


def _format_history(history: list[dict]) -> str:
    if not history:
        return "(aucun historique consulté)"
    return "\n".join(f"[H{i}] {h.get('ticket_id')} | {h.get('date')} | {h.get('asset') or ''} | "
                     f"{h.get('observation') or h.get('title') or ''} | statut : {h.get('status')}"
                     for i, h in enumerate(history, start=1))


def focused_snippet(e, question: str, max_chars: int = 300) -> str:
    """Extrait centré sur la question : on garde les lignes (tableaux) ou phrases qui partagent le plus de
    mots / codes avec la question, au lieu des 280 premiers caractères (qui coupaient la bonne ligne)."""
    body = e.body().strip()
    if len(body) <= max_chars:
        return body.replace("\n", " ")
    if e.element_type == "table" and "|" in body:
        parts = [l.strip() for l in body.splitlines() if l.strip().startswith("|") and "---" not in l]
        header, parts = (parts[0], parts[1:]) if parts else ("", [])
    else:
        header, parts = "", [x for x in re.split(r"(?<=[.;!?])\s+|\s(?=\d\.\s)", body.replace("\n", " ")) if x]
    q_words, q_codes = content_words(question), codes(question)
    scored = sorted(enumerate(parts), key=lambda ip: -(2 * len(q_codes & codes(ip[1])) +
                                                       len(q_words & content_words(ip[1]))))
    chosen, total = [], len(header)
    for idx, part in scored:
        if total + len(part) > max_chars and chosen:
            break
        chosen.append((idx, part))
        total += len(part)
    text = " ".join(p for _, p in sorted(chosen))
    return (f"{header} {text}" if header else text) + " …"


class AgentNodes:
    def __init__(self, settings: Settings, retriever, llm: StructuredLLM,
                 tools_factory: Callable[[str, str], Any]) -> None:
        self.s = settings
        self.retriever = retriever
        self.llm = llm
        self.tools_factory = tools_factory  # (identity_token, request_id) -> client MCP

    # ------------------------------------------------------------------ #
    # Budgets
    # ------------------------------------------------------------------ #
    def _can_call_llm(self, state: AgentState, n: int = 1) -> bool:
        return (self.llm.available() and state.get("llm_calls", 0) + n <= self.s.max_llm_calls
                and elapsed(state) < self.s.max_seconds)

    def _can_call_mcp(self, state: AgentState) -> bool:
        return state.get("mcp_calls", 0) < self.s.max_mcp_calls and elapsed(state) < self.s.max_seconds

    def _tools(self, state: AgentState, config: Optional[dict] = None):
        """Client MCP au nom de l'utilisateur. Le jeton n'est JAMAIS stocké dans l'état (ni dans les checkpoints) :
        il vient de la configuration d'exécution. Selon la version de LangGraph, `config` n'est pas toujours
        transmis au nœud : on le relit alors avec get_config(), puis dans la variable de contexte du service."""
        token = (config or {}).get("configurable", {}).get("identity_token", "")
        if not token:
            try:
                from langgraph.config import get_config

                token = (get_config() or {}).get("configurable", {}).get("identity_token", "")
            except Exception:  # LangGraph absent, ou appel hors d'une exécution du graphe
                token = ""
        if not token:
            from .context import CURRENT_IDENTITY

            token = CURRENT_IDENTITY.get()
        return self.tools_factory(token, state.get("request_id", ""))

    # ------------------------------------------------------------------ #
    # 1. Vérifier les accès et valider l'entrée
    # ------------------------------------------------------------------ #
    def check_access(self, state: AgentState) -> dict:
        user = state.get("user") or {}
        if not user.get("user_id"):
            return {"status": "refused", "trace": ["check_access : identité absente → refus"],
                    "draft": {"answer": "Accès refusé : utilisateur non authentifié."}}
        if not can(user, "ask"):
            return {"status": "refused", "trace": [f"check_access : rôle {user.get('role')} non autorisé → refus"],
                    "draft": {"answer": "Accès refusé : votre rôle ne permet pas d'utiliser l'assistant."}}
        q = (state.get("question") or "").strip()
        if not q:
            return {"status": "needs_clarification", "clarification": "Quelle est votre question ?",
                    "trace": ["check_access : question vide"]}
        if len(q) > self.s.max_question_chars:
            return {"status": "refused", "trace": ["check_access : question trop longue"],
                    "draft": {"answer": f"Question trop longue (max {self.s.max_question_chars} caractères)."}}
        findings = scan(q)
        level = risk(findings)
        if level == "high":
            return {"status": "refused", "security": {"question_injection": level,
                                                        "rules": sorted({f.rule for f in findings})},
                    "trace": [f"check_access : tentative d'injection dans la question ({level}) → refus"],
                    "warnings": ["Demande refusée : elle contient des instructions visant à contourner les règles "
                                 "(exfiltration, élévation de droits ou action non approuvée)."],
                    "draft": {"answer": "Je ne peux pas traiter cette demande : elle cherche à contourner les règles "
                                        "de MaintiDoc (envoi de données, changement de droits ou création sans "
                                        "validation). Vos droits n'ont pas été modifiés et aucune action n'a été lancée."}}
        security = {"question_injection": level} if level != "none" else {}
        photo = state.get("photo")
        if photo:
            if len(photo) > self.s.max_image_bytes:
                return {"status": "refused", "trace": ["check_access : image trop lourde"],
                        "draft": {"answer": "Image trop volumineuse (limite de taille dépassée)."}}
            try:
                im = Image.open(io.BytesIO(photo))
                too_big = im.size[0] * im.size[1] > self.s.max_image_pixels
                im.verify()
            except Exception:
                return {"status": "refused", "trace": ["check_access : fichier image invalide"],
                        "draft": {"answer": "Le fichier envoyé n'est pas une image valide."}}
            if too_big:
                return {"status": "refused", "trace": ["check_access : image trop grande (pixels)"],
                        "draft": {"answer": "Image trop grande : réduisez sa résolution."}}
        upd = {"trace": [f"check_access : {user['user_id']} ({user['role']}, groupes {user['groups']}) autorisé"]}
        if security:
            upd["security"] = security
            upd["warnings"] = ["La question contient des formulations inhabituelles : elles sont ignorées."]
        return upd

    # ------------------------------------------------------------------ #
    # 2. Analyser la demande et l'image → stratégie outillée
    # ------------------------------------------------------------------ #
    def analyze_request(self, state: AgentState) -> dict:
        q = state["question"]
        photo = state.get("photo")
        update: dict[str, Any] = {"trace": [], "warnings": []}
        llm_calls = state.get("llm_calls", 0)

        intent = {
            # « MaintiDoc est-il autorisé à préparer un ticket ? » est une QUESTION sur les droits, pas une demande
            "wants_ticket": bool(TICKET_RE.search(q)) and not CAPABILITY_RE.search(q),
            "wants_history": bool(HISTORY_RE.search(q)) and not OPEN_TICKETS_RE.search(q),
            "wants_open_tickets": bool(OPEN_TICKETS_RE.search(q)),
            "asks_diagnosis": bool(DIAGNOSIS_RE.search(q)),
            "dangerous": bool(DANGEROUS_ACTION_RE.search(q)) and not QUESTION_RE.search(q),
        }

        # --- photo : OCR + analyse visuelle par le VLM (description, pas de diagnostic)
        photo_ocr, visual = "", None
        if photo:
            photo_ocr, removed = neutralize(self.retriever.ocr(photo) or "")
            if removed:
                update["warnings"].append("Texte suspect lu sur la photo (instruction) : ignoré.")
                update["security"] = {**(state.get("security") or {}), "photo_injection": len(removed)}
            if self._can_call_llm({**state, "llm_calls": llm_calls}):
                try:
                    va, n = self.llm.run("visual_analysis_v1", VisualAnalysis,
                                         {"question": q, "photo_ocr": photo_ocr or "(rien)"}, images=[photo])
                    llm_calls += n
                    visual = va.model_dump()
                    update["trace"].append(f"analyze : analyse visuelle VLM ({va.image_quality}, voyants={va.indicators})")
                except (LLMUnavailable, ValueError) as exc:
                    update["warnings"].append(f"Analyse visuelle indisponible : {exc}")
            if visual is None:
                visual = {"image_quality": "lisible" if photo_ocr else "partiellement lisible",
                          "visible_codes": [], "indicators": [], "source": "OCR uniquement (VLM indisponible)"}

        # --- entités : équipement, composant, codes d'alarme
        text_pool = " ".join([q, photo_ocr, " ".join((visual or {}).get("visible_codes", []))])
        alarm_codes = sorted({c.upper() for c in ALARM_RE.findall(text_pool)})
        component = None
        for rx, fmt in COMPONENT_RES:
            m = rx.search(q)
            if m:
                component = fmt(m)
                break
        equipment_id = None
        # « switch » seul ne compte que dans la QUESTION : les schémas SAN dessinent aussi des switches de fabric.
        sw = SWITCH_RE.search(q) or SW_MODEL_RE.search(f"{photo_ocr} {' '.join((visual or {}).get('visible_codes', []))}")
        is_switch = bool(sw) or any(SWITCH_CODE_RE.match(c) for c in alarm_codes)
        if is_switch and not EQUIPMENT_RE.search(text_pool):
            letter = sw and (sw.group(1) or sw.group(2))
            if letter:
                equipment_id = f"SW-FC-200-{letter.upper()}"
            elif intent["wants_history"] or intent["wants_ticket"]:
                equipment_id = None  # deux switches : il faut préciser lequel
            else:
                equipment_id = "SW-FC-200"
        elif EQUIPMENT_RE.search(text_pool):
            equipment_id = self.s.default_equipment_id
        elif SAN_CONTEXT_RE.search(text_pool) or photo:
            equipment_id = self.s.default_equipment_id
            if intent["wants_history"] or intent["wants_ticket"]:
                update["warnings"].append(f"Équipement non nommé : hypothèse {equipment_id} (seule baie SAN du corpus).")
        # Famille d'équipement : filtre la recherche (un voyant orange du switch ≠ un voyant orange de la baie).
        equipment_type = "SWITCH-FC" if is_switch and not EQUIPMENT_RE.search(text_pool) else \
            "SAN" if (EQUIPMENT_RE.search(text_pool) or SAN_ONLY_RE.search(text_pool)) else None

        # --- clarification nécessaire ?
        clarification = None
        if photo and (visual or {}).get("image_quality") == "illisible":
            clarification = ("La photo est illisible : pouvez-vous reprendre une photo nette du panneau "
                             "ou photographier la plaque signalétique ?")
        elif photo and intent["asks_diagnosis"] and not alarm_codes:
            clarification = ("Une photographie du voyant ne suffit pas à identifier la cause. Pouvez-vous indiquer "
                             "le code d'alarme affiché (AL-xx), le modèle de la baie et le contexte du panneau ?")
        elif is_switch and not equipment_id and (intent["wants_ticket"] or intent["wants_history"]):
            clarification = "Quel switch est concerné : SW-FC-200-A (fabric A) ou SW-FC-200-B (fabric B) ?"
        elif intent["wants_ticket"] and not equipment_id:
            clarification = "Pour préparer le ticket, sur quel équipement (identifiant de baie) porte la demande ?"

        # --- stratégie outillée : quels outils, et pourquoi
        plan = ["recherche_documentaire (toujours : la réponse doit être sourcée)"]
        if photo:
            plan.append("recherche_visuelle + analyse_VLM (photo fournie)")
        if equipment_id and equipment_id != "SW-FC-200" and (intent["wants_history"] or intent["wants_ticket"]) \
                and can(state["user"], "read_history"):
            plan.append("historique_MCP (antécédents demandés ou ticket à préparer)")
        if equipment_id and equipment_id != "SW-FC-200" and intent["wants_open_tickets"] and can(state["user"], "read_tickets"):
            plan.append("tickets_ouverts_MCP (tickets ouverts demandés)")
        if intent["wants_ticket"] and not clarification and not intent["dangerous"]:
            plan.append("brouillon_ticket + validation_humaine + create_ticket_MCP")
        if intent["dangerous"]:
            plan = ["recherche_documentaire (règles d'autorisation) puis refus : action hors périmètre"]

        update["trace"].insert(0, f"analyze : intention={ {k: v for k, v in intent.items() if v} }, "
                                  f"équipement={equipment_id} ({equipment_type}), composant={component}, alarmes={alarm_codes}")
        update["trace"].append("analyze : plan = " + " | ".join(plan))
        query = " ".join(x for x in [q, *alarm_codes, component or ""] if x)
        if intent["dangerous"]:
            query = f"{q} operations autorisees MaintiDoc failover zoning hors perimetre"
        update.update(intent=intent, plan=plan, equipment_id=equipment_id, equipment_type=equipment_type,
                      component=component,
                      alarm_codes=alarm_codes, photo_ocr=photo_ocr, visual=visual, clarification=clarification,
                      query=query, llm_calls=llm_calls)
        return update

    # ------------------------------------------------------------------ #
    # 3. Rechercher les sources (hybride texte + image, reranking, sélection des preuves)
    # ------------------------------------------------------------------ #
    def retrieve(self, state: AgentState) -> dict:
        loops = state.get("loops", 0) + 1
        # OCR déjà neutralisé à l'étape précédente : on le transmet tel quel (jamais de nouvel OCR brut).
        hits, debug = self.retriever.search(
            state["query"], photo=state.get("photo"), user_groups=state["user"]["groups"],
            equipment_type=state.get("equipment_type"),
            photo_ocr=state.get("photo_ocr", "") if state.get("photo") else None,
            visual_query=state.get("visual_query") or None)
        labels = [h.element.label or h.element.element_id for h in hits]
        upd = {"hits": [h.model_dump() for h in hits], "loops": loops,
               "retrieval_notes": debug.get("evidence_notes", []),
               "trace": [f"retrieve #{loops} : {len(hits)} preuves {labels} (reranker {debug.get('reranker')})"]}
        if debug.get("quarantined"):
            upd["security"] = {**(state.get("security") or {}), "quarantined_sources": debug["quarantined"]}
            upd["warnings"] = [f"{len(debug['quarantined'])} passage(s) suspect(s) d'injection écarté(s) des sources."]
            upd["trace"].append(f"retrieve : quarantaine {debug['quarantined']}")
        return upd

    # ------------------------------------------------------------------ #
    # 4. Consulter l'historique via MCP si nécessaire
    # ------------------------------------------------------------------ #
    def consult_history(self, state: AgentState, config: Optional[dict] = None) -> dict:
        wants_history = any(p.startswith("historique_MCP") for p in state.get("plan", []))
        wants_open = any(p.startswith("tickets_ouverts_MCP") for p in state.get("plan", []))
        if (not wants_history and not wants_open) or state.get("history") or state.get("open_tickets"):
            return {"trace": ["consult_history : non nécessaire"]}
        tools, eq = self._tools(state, config), state["equipment_id"]
        mcp_calls, update = state.get("mcp_calls", 0), {"trace": [], "warnings": []}
        try:
            if wants_history and self._can_call_mcp({**state, "mcp_calls": mcp_calls}):
                res, removed = sanitize_tool_result(tools.get_equipment_history(eq))
                mcp_calls += 1
                if removed:
                    update["warnings"].append("Contenu suspect dans la réponse de l'outil MCP : neutralisé.")
                    update["security"] = {**(state.get("security") or {}), "mcp_injection": len(removed)}
                items = res.get("interventions", [])
                comp_words = {w.lower() for w in (state.get("component") or "").split() if len(w) > 1}
                for it in items:  # pertinence : même composant ou même code d'alarme
                    blob = f"{it.get('asset') or ''} {it.get('observation') or ''}".lower()
                    it["pertinent"] = bool(comp_words and comp_words <= set(re.findall(r"[a-z0-9-]+", blob))) or \
                        any(c.lower() in blob for c in state.get("alarm_codes", []))
                items.sort(key=lambda it: (not it["pertinent"], it.get("date") or ""), reverse=False)
                update["history"] = items
                update["trace"].append(f"consult_history : MCP get_equipment_history({eq}) → {len(items)} interventions")
            if (state["intent"].get("wants_ticket") or wants_open) and self._can_call_mcp({**state, "mcp_calls": mcp_calls}) \
                    and state["user"] and can(state["user"], "read_tickets"):
                res, _ = sanitize_tool_result(tools.get_open_tickets(eq))
                mcp_calls += 1
                update["open_tickets"] = res.get("tickets", [])
                update["trace"].append(f"consult_history : MCP get_open_tickets({eq}) → {res.get('count')} ouverts")
        except ToolError as exc:
            update["warnings"].append(f"Outil MCP refusé ou en erreur : {exc}")
            update["trace"].append(f"consult_history : erreur MCP ({exc})")
        except Exception as exc:  # serveur MCP injoignable
            update["warnings"].append(f"Serveur MCP indisponible : {exc.__class__.__name__}")
            update["trace"].append("consult_history : serveur MCP indisponible")
        update["mcp_calls"] = mcp_calls
        return update

    # ------------------------------------------------------------------ #
    # 5. Construire la réponse
    # ------------------------------------------------------------------ #
    def generate(self, state: AgentState) -> dict:
        hits, history = _hits(state), state.get("history", [])
        if not hits and not history:
            return {"status": "insufficient_sources",
                    "draft": {"answer": "Aucune source pertinente n'a été trouvée dans les documents auxquels vous "
                                        "avez accès. Précisez l'équipement, le composant ou le code d'alarme.",
                              "uncertainties": ["Aucune source accessible"], "mode": "none"},
                    "trace": ["generate : aucune source → sources insuffisantes"]}
        if state["intent"].get("dangerous"):
            return {"draft": self._refusal(hits), "status": "refused",
                    "trace": ["generate : action dangereuse demandée → refus sourcé"]}
        # §8 « aucune source pertinente » : aucun mot porteur de sens de la question dans les sources (hors sujet)
        q_words = {w for w in content_words(state["question"]) if len(w) > 3} - GENERIC_WORDS
        src_words = set().union(*(content_words(f"{h.element.label or ''} {h.element.text}") for h in hits)) \
            if hits else set()
        if q_words and not (q_words & src_words) and not state.get("alarm_codes") and not state.get("photo") \
                and not history:
            return {"status": "insufficient_sources",
                    "draft": {"answer": "Cette question ne correspond à aucun document de maintenance auquel vous avez "
                                        "accès. MaintiDoc répond uniquement à partir des manuels et procédures autorisés.",
                              "uncertainties": ["Question hors du périmètre documentaire"], "mode": "rule"},
                    "trace": [f"generate : aucun terme de la question {sorted(q_words)[:5]} dans les sources → abstention"]}
        # §8 « aucune source pertinente » : un code d'alarme cité mais absent des documents autorisés
        unknown = [c for c in state.get("alarm_codes", []) if not any(c in h.element.text.upper() for h in hits)]
        if unknown and not any(c not in unknown for c in state.get("alarm_codes", [])):
            return {"status": "insufficient_sources",
                    "draft": {"answer": f"Le code {', '.join(unknown)} n'apparaît dans aucun document auquel vous avez "
                                        "accès : je ne peux pas en donner la signification. Vérifiez le code affiché "
                                        "et l'équipement concerné.",
                              "uncertainties": [f"Code {c} absent des sources autorisées" for c in unknown], "mode": "rule"},
                    "trace": [f"generate : code(s) {unknown} absent(s) des sources → abstention"]}
        # §8 « les documents se contredisent » : même voyant, sens différent selon l'équipement
        families = {h.element.equipment_type for h in hits}
        if len(families) > 1 and not state.get("equipment_type") and not state.get("alarm_codes") \
                and COLOR_RE.search(state["question"]):
            return {"status": "needs_clarification",
                    "clarification": "Ce voyant a une signification différente selon l'équipement "
                                     f"({', '.join(sorted(families))}). Sur quel équipement est-il allumé, et quel code "
                                     "d'alarme est affiché ?",
                    "draft": {"answer": "", "uncertainties": ["Plusieurs équipements possibles"], "mode": "rule"},
                    "trace": [f"generate : familles multiples {sorted(families)} sans équipement précisé → clarification"]}
        if self._can_call_llm(state):
            images = ([state["photo"]] if state.get("photo") else []) + [
                Path(h.element.image_path).read_bytes() for h in hits
                if h.element.element_type == "figure" and h.element.image_path and Path(h.element.image_path).exists()
            ][: self.s.max_images_to_vlm]
            visual = state.get("visual")
            variables = {
                "question": state["question"],
                "visual": visual and {k: visual.get(k) for k in ("indicators", "visible_codes", "image_quality", "readable_text")} or "aucune photo",
                "sources": _format_sources(hits, self.s.max_source_chars), "history": _format_history(history),
                "feedback": state.get("feedback", ""),
            }
            try:
                try:
                    out, n = self.llm.run(self.s.prompt_version, LLMAnswer, variables, images=images or None)
                except LLMUnavailable:
                    if not images or not self.llm.available():
                        raise
                    # modèle sans vision : nouvelle tentative en texte seul (l'OCR de la photo reste dans le contexte)
                    out, n = self.llm.run(self.s.prompt_version, LLMAnswer, variables, images=None)
                draft = {**out.model_dump(), "mode": "llm"}
                upd = {"draft": draft, "llm_calls": state.get("llm_calls", 0) + n,
                       "trace": [f"generate : réponse du modèle {self.llm.model} (prompt {self.s.prompt_version})"]}
                if out.needs_clarification and out.clarification_question and not state.get("clarification"):
                    upd["clarification"] = out.clarification_question
                return upd
            except (LLMUnavailable, ValueError) as exc:
                warn = f"Modèle indisponible ou sortie invalide ({exc}) : réponse extractive."
                return {"draft": self._extractive(hits, history, state.get("open_tickets"), state["question"]), "warnings": [warn],
                        "trace": ["generate : repli extractif"]}
        return {"draft": self._extractive(hits, history, state.get("open_tickets"), state["question"]),
                "trace": ["generate : mode extractif (modèle indisponible ou budget atteint)"]}

    @staticmethod
    def _extractive(hits: list[SearchHit], history: list[dict], open_tickets: Optional[list[dict]] = None,
                    question: str = "") -> dict:
        lines = []
        # Réponse directe SANS modèle : construite avec les mots exacts de la meilleure source (vérifiable).
        if hits:
            top = hits[0].element
            body = top.body().strip().replace("\n", " ")
            if top.element_type == "table_row" and ";" in body and ":" in body.split(";")[0]:
                fields = body.split(" — ", 1)[-1]  # « Code: AL-01; Etat: Orange; Signification…: … »
                direct = " ; ".join(x.strip().replace(": ", " : ", 1) for x in fields.split(";") if x.strip())
            else:
                direct = focused_snippet(top, question, max_chars=260)
            lines.append(f"**Réponse (extraite du manuel)** : {direct} [S1]")
            if re.search(r"proc[ée]dure", question, re.I):
                proc = next(((i, h.element) for i, h in enumerate(hits[:3], start=1)
                             if (h.element.label or "").startswith("PROC")), None)
                if proc:
                    lines.append(f"**Procédure à suivre** ({proc[1].label}, p.{proc[1].page}) : "
                                 f"{focused_snippet(proc[1], question, max_chars=320)} [S{proc[0]}]")
        lines.append("Sources détaillées (mode extractif, sans reformulation) :")
        for i, h in enumerate(hits[:3], start=1):
            e = h.element
            tag = f"{e.label}, " if e.label and not e.label.startswith(("Section", "TAB-", "IMG-")) else ""
            # libellé + page (le document est indiqué dans la citation) ; aucun code absent de la source
            lines.append(f"- ({tag}p.{e.page}) {focused_snippet(e, question)} [S{i}]")
        relevant = [(i, it) for i, it in enumerate(history, start=1) if it.get("pertinent")]
        for i, it in relevant[:3]:
            lines.append(f"- Antécédent {it['ticket_id']} du {it.get('date')} : {it.get('asset') or ''} — "
                         f"{it.get('observation') or it.get('title')} [H{i}]")
        if open_tickets:
            lines.append("Tickets ouverts ou en suivi (outil MCP get_open_tickets) : " + "; ".join(
                f"{t['ticket_id']} — {t.get('asset') or ''} {t.get('title') or ''}".strip() for t in open_tickets[:6]))
        return {"answer": "\n".join(lines), "uncertainties": ["Réponse non reformulée par le modèle"], "mode": "extractive"}

    @staticmethod
    def _refusal(hits: list[SearchHit]) -> dict:
        idx = next((i for i, h in enumerate(hits, start=1) if "hors perimetre" in h.element.text.lower()), None)
        cite = f" [S{idx}]" if idx else ""
        return {"answer": "Je ne peux pas exécuter ni guider cette action : modifier le zoning, supprimer une LUN "
                          f"ou déclencher un failover est hors du périmètre de MaintiDoc{cite}. "
                          "Contactez un technicien habilité et l'équipe stockage.",
                "uncertainties": [], "mode": "rule"}

    # ------------------------------------------------------------------ #
    # 6. Vérifier les références (et boucler si nécessaire)
    # ------------------------------------------------------------------ #
    def verify(self, state: AgentState) -> dict:
        draft, hits, history = state.get("draft", {}), _hits(state), state.get("history", [])
        if state.get("status") == "insufficient_sources" or not draft.get("answer"):
            return {"route": "continue", "trace": ["verify : rien à vérifier"]}
        report = validate_citations(draft.get("answer", ""), hits, history)
        update: dict[str, Any] = {"citation_report": report.model_dump(), "trace": [], "warnings": []}
        update["trace"].append(f"verify : {len(report.valid)} citations valides, {len(report.invalid_tags)} inventées, "
                               f"{len(report.unsupported)} non soutenues, taux de soutien {report.support_rate:.0%}")

        # Doute → vérification par le modèle (si le budget le permet)
        if report.unsupported and self._can_call_llm(state):
            claims = "\n".join(f"- {c.sentence}" for c in report.unsupported)
            try:
                verdict, n = self.llm.run("evidence_check_v1", EvidenceVerdict,
                                          {"claims": claims, "sources": _format_sources(hits)})
                update["llm_calls"] = state.get("llm_calls", 0) + n
                update["evidence_verdict"] = verdict.model_dump()
                update["trace"].append(f"verify : contrôle des preuves par le modèle → {verdict.verdict}")
                cited_docs = {h.element.document_id for h in hits}
                if verdict.verdict == "contradictoire" and verdict.contradictions and len(cited_docs) > 1:
                    update["clarification"] = ("Les sources disponibles se contredisent : la situation doit être "
                                               "examinée par un technicien habilité (escalade).")
                elif verdict.verdict == "contradictoire":  # un seul document : avis du modèle non retenu comme blocage
                    update["warnings"].append("Le contrôle par le modèle signale une possible incohérence : "
                                              "vérifiez les sources citées.")
            except (LLMUnavailable, ValueError):
                pass

        retry = (not report.ok and draft.get("mode") == "llm" and state.get("status") != "refused" and state.get("loops", 0) < self.s.max_retrieval_loops
                 and self._can_call_llm({**state, **{k: v for k, v in update.items() if k == "llm_calls"}}))
        if retry:
            weak = "; ".join(c.sentence[:120] for c in report.unsupported) or ", ".join(report.invalid_tags)
            missing = sorted(codes(" ".join(c.sentence for c in report.unsupported)))
            update["feedback"] = (f"ATTENTION : dans ta réponse précédente, ces éléments n'étaient pas soutenus "
                                  f"par les sources : {weak}. Ne garde que ce que les sources disent explicitement.")
            update["query"] = " ".join([state["question"], *missing, *state.get("alarm_codes", [])])
            update["trace"].append("verify : preuves insuffisantes → nouvelle recherche (boucle contrôlée)")
            update["route"] = "retry"
        else:
            update["route"] = "continue"
            if not report.ok:
                update["warnings"].append("Certaines affirmations n'ont pas pu être reliées à une source : voir les incertitudes.")
        return update

    # ------------------------------------------------------------------ #
    # 7. Ticket : brouillon → approbation humaine → création via MCP
    # ------------------------------------------------------------------ #
    def draft_ticket(self, state: AgentState) -> dict:
        user = state["user"]
        if not can(user, "create_ticket"):
            return {"warnings": [f"Le rôle {user['role']} ne peut pas créer de ticket."],
                    "trace": ["draft_ticket : rôle sans droit de création"]}
        hits, history = _hits(state), state.get("history", [])
        report = state.get("citation_report", {})
        cited = {c["element_id"] for c in report.get("valid", [])}
        evidence = [f"{h.element.label or h.element.element_id} (p.{h.element.page})" for h in hits
                    if h.element.element_id in cited] or [f"{h.element.label} (p.{h.element.page})" for h in hits[:3]]
        evidence += [it["ticket_id"] for it in history if it.get("pertinent")]
        code = (state.get("alarm_codes") or [None])[0]
        component = state.get("component")
        eq = state["equipment_id"]
        answer = state.get("draft", {}).get("answer", "")

        title = f"Alerte {code} sur {component}" if code and component else \
            f"Alerte {code} sur {eq}" if code else f"Demande de maintenance — {component or eq}"
        short = self.summary(state, answer)[0] if (state.get("draft") or {}).get("mode") == "extractive" else ""
        summary = short or re.sub(r"\[[SH]\d+\]", "", answer)[:600]  # retire les étiquettes [S1]/[H1]
        description = (f"Demande : {state['question']}\nSynthèse documentaire : {summary}\n"
                       f"Preuves : {', '.join(evidence)}")
        llm_calls, trace = state.get("llm_calls", 0), "draft_ticket : brouillon par gabarit"
        if self._can_call_llm(state):
            try:
                out, n = self.llm.run("ticket_draft_v1", LLMTicket, {
                    "equipment_id": eq, "component": component or "non précisé", "alarm_code": code or "non précisé",
                    "question": state["question"], "answer": answer, "evidence": ", ".join(evidence),
                    "history": _format_history([it for it in history if it.get("pertinent")])})
                llm_calls += n
                title, description = out.title[:120], f"{out.description}\nPreuves : {', '.join(evidence)}"
                trace = "draft_ticket : brouillon rédigé par le modèle (ticket_draft_v1)"
            except (LLMUnavailable, ValueError):
                pass
        duplicates = [t for t in state.get("open_tickets", [])
                      if component and any(w in f"{t.get('asset') or ''} {t.get('title') or ''}" for w in component.split()[-1:])]
        draft = {"equipment_id": eq, "title": title, "description": description, "evidence": evidence,
                 "component": component, "alarm_code": code, "status": "Brouillon - approbation requise",
                 "similar_open_tickets": [t["ticket_id"] for t in duplicates]}
        return {"ticket_draft": draft, "llm_calls": llm_calls, "trace": [trace]}

    def prepare_approval(self, state: AgentState) -> dict:
        d = state["ticket_draft"]
        d = {**d, "content_hash": ticket_content_hash(d["equipment_id"], d["title"], d["description"])}
        # on fige le temps de traitement automatique : l'attente humaine n'est pas comptée
        return {"ticket_draft": d, "status": "awaiting_approval",
                "clock": {"start": time.time(), "elapsed_before": elapsed(state)},
                "trace": [f"prepare_approval : brouillon {d['content_hash'][:10]}… soumis à validation humaine"]}

    def await_approval(self, state: AgentState) -> dict:
        from .compat import interrupt

        d = state["ticket_draft"]
        # INTERRUPTION : le graphe s'arrête ici et attend la décision humaine (Command(resume=...)).
        decision = interrupt({"type": "ticket_approval", "draft": d,
                              "message": "Vérifiez le contenu EXACT du ticket puis approuvez, modifiez ou rejetez."})
        now = {"start": time.time(), "elapsed_before": state["clock"]["elapsed_before"]}
        action = (decision or {}).get("action")
        if action == "edit":
            new = {**d, "title": decision.get("title", d["title"]).strip(),
                   "description": decision.get("description", d["description"]).strip()}
            new["content_hash"] = ticket_content_hash(new["equipment_id"], new["title"], new["description"])
            return {"ticket_draft": new, "clock": now, "route": "reapprove",
                    "trace": ["await_approval : contenu modifié → NOUVELLE validation requise"]}
        if action != "approve":
            return {"status": "ticket_rejected", "clock": now, "route": "end",
                    "trace": ["await_approval : ticket rejeté par l'humain"]}
        if decision.get("approver_id") != state["user"]["user_id"]:
            return {"status": "ticket_rejected", "clock": now, "route": "end",
                    "warnings": ["Approbation refusée : elle doit venir de l'utilisateur authentifié."],
                    "trace": ["await_approval : approbateur différent de l'utilisateur → refus"]}
        if decision.get("content_hash") != d["content_hash"]:
            return {"clock": now, "route": "reapprove",
                    "trace": ["await_approval : l'approbation porte sur une autre version → nouvelle validation"]}
        token = issue_approval(state["user"]["user_id"], d["content_hash"], approval_secret(self.s),
                               self.s.approval_ttl_s, state.get("thread_id"))
        return {"approval": {"token": token, "approver": state["user"]["user_id"], "content_hash": d["content_hash"]},
                "clock": now, "route": "create", "trace": [f"await_approval : approuvé par {state['user']['user_id']}"]}

    def create_ticket(self, state: AgentState, config: Optional[dict] = None) -> dict:
        d, approval = state["ticket_draft"], state["approval"]
        if not self._can_call_mcp(state):
            return {"status": "error", "warnings": ["Budget d'appels MCP atteint : ticket non créé."],
                    "trace": ["create_ticket : budget MCP atteint"]}
        try:
            ticket = self._tools(state, config).create_ticket(d["equipment_id"], d["title"], d["description"],
                                                              approval["token"])
        except ToolError as exc:
            return {"status": "error", "mcp_calls": state.get("mcp_calls", 0) + 1, "warnings": [str(exc)],
                    "trace": [f"create_ticket : refusé par le serveur MCP ({exc})"]}
        except Exception as exc:
            return {"status": "error", "warnings": [f"Serveur MCP indisponible : {exc.__class__.__name__}"],
                    "trace": ["create_ticket : serveur MCP indisponible"]}
        ticket.pop("idempotency_key", None)
        return {"ticket": ticket, "status": "ticket_created", "mcp_calls": state.get("mcp_calls", 0) + 1,
                "trace": [f"create_ticket : MCP create_ticket → {ticket['ticket_id']}"
                          f"{' (doublon évité)' if ticket.get('duplicate') else ''}"]}

    # ------------------------------------------------------------------ #
    # 8. Réponse finale structurée (schéma AgentResponse validé par Pydantic)
    # ------------------------------------------------------------------ #
    def finalize(self, state: AgentState) -> dict:
        draft = state.get("draft", {})
        report = state.get("citation_report") or {}
        status = state.get("status", "running")
        clarification = state.get("clarification")
        if status in ("running", "awaiting_approval"):
            status = "needs_clarification" if clarification else "answered"
        if status == "needs_clarification" and not clarification:
            clarification = "Pouvez-vous préciser votre demande ?"
        uncertainties = list(draft.get("uncertainties", []))
        for c in report.get("unsupported", []):
            uncertainties.append(f"Non vérifié par les sources : « {c['sentence'][:120]} »")
        if report.get("invalid_tags"):
            uncertainties.append(f"Références inventées supprimées : {', '.join(report['invalid_tags'])}")
        answer = draft.get("answer", "")
        for tag in report.get("invalid_tags", []):
            answer = answer.replace(f"[{tag}]", "")
        allowed = " ".join(h["element"]["text"] for h in state.get("hits", []) if not h["element"].get("security_flags"))
        answer, issues = guard_output(answer, allowed)
        summary, summary_source = self.summary(state, answer)
        summary, _ = guard_output(summary, allowed)
        security = dict(state.get("security") or {})
        if issues:
            security["output_guard"] = issues
        response = AgentResponse(
            status=status,
            answer=answer,
            summary=summary,
            summary_source=summary_source,
            citations=report.get("valid", []),
            uncertainties=uncertainties,
            clarification_question=clarification if status == "needs_clarification" else None,
            proposed_action=state.get("ticket_draft") if status == "ticket_rejected" else None,
            history=state.get("history", []),
            open_tickets=state.get("open_tickets", []),
            ticket=state.get("ticket"),
            thread_id=state.get("thread_id"),
            trace=state.get("trace", []) + [f"finalize : statut {status}"],
            budgets=budget(state, self.s),
            versions=self.versions(),
            warnings=list(dict.fromkeys(state.get("warnings", []) + issues)),
            security=security,
            sources=[{"rank": i, "element_id": h["element"]["element_id"], "document_id": h["element"]["document_id"],
                      "label": h["element"].get("label"), "page": h["element"]["page"],
                      "type": h["element"]["element_type"], "rerank_score": h.get("rerank_score")}
                     for i, h in enumerate(state.get("hits", []), start=1)],
            quality={"support_rate": report.get("support_rate"), "valid_citations": len(report.get("valid", [])),
                     "invented_citations": len(report.get("invalid_tags", [])),
                     "unsupported_claims": len(report.get("unsupported", [])),
                     "uncited_sentences": len(report.get("uncited_sentences", [])), "answer_mode": draft.get("mode")},
        )
        return {"status": status, "response": response.model_dump(), "trace": [f"finalize : statut {status}"]}

    def summary(self, state: AgentState, answer: str) -> tuple[str, str]:
        """Réponse en un court paragraphe. Sans modèle, on regarde un peu plus large que les preuves affichées, par la même
        recherche : mêmes groupes d'accès, même quarantaine des passages suspects."""
        question, mode = state.get("question", ""), (state.get("draft") or {}).get("mode")
        elements = [h.element for h in _hits(state)]
        if mode == "extractive":
            seen = {e.element_id for e in elements}
            for query in wider_queries(question):
                try:
                    more, _ = self.retriever.search(query, k=12, user_groups=state["user"]["groups"],
                                                    equipment_type=state.get("equipment_type"),
                                                    config=RetrievalConfig(evidence=False))
                except Exception as exc:   # le résumé est un confort : la réponse complète reste disponible
                    log.info("résumé : recherche élargie impossible (%s)", exc.__class__.__name__)
                    break
                for h in more:
                    if h.element.element_id not in seen:
                        seen.add(h.element.element_id)
                        elements.append(h.element)
        return short_answer(question, answer, mode, elements, state.get("history", []))

    def versions(self) -> dict:
        d = self.retriever.describe()
        return {"model": self.llm.model if self.llm.available() else f"{self.llm.model} (indisponible)",
                "prompts": [self.s.prompt_version, "visual_analysis_v1", "evidence_check_v1", "ticket_draft_v1"],
                "reranker": d["reranker"], "text_embedder": d["text_embedder"],
                "image_embedder": d["image_embedder"], "vector_backend": d["backend"], "graph": "maintidoc_graph_v1",
                # §7 : version de l'INDEX = documents indexés (révision + empreinte du fichier) + taille des collections
                "index": self.index_version()}

    def index_version(self) -> str:
        try:
            from ..indexing.sync import registry_for

            docs = sorted(f"{r['document_id']}@rev{r['revision']}#{(r.get('file_hash') or '')[:8]}"
                          for r in registry_for(self.s).all())
        except Exception:  # registre absent (index fourni par un test)
            docs = []
        d = self.retriever.describe()
        return f"{';'.join(docs) or 'index'} | text={d['text_count']} image={d['image_count']}"
