"""Vues de démonstration des étiquettes « État actuel » à « 7 — Déploiement » (onglet « Étiquettes » de l'interface).

Rien n'est simulé : chaque vue appelle les vrais composants (registre et base vectorielle, recherche hybride,
graphe LangGraph, outils MCP) avec l'identité de l'utilisateur connecté. Les mêmes contrôles s'appliquent :
permissions du rôle, documents filtrés par groupe, appels MCP revérifiés par le serveur.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Optional

from ..retrieval.retriever import RetrievalConfig
from ..security import acl

# Graphe de l'étiquette 3 : mêmes nœuds et transitions que maintidoc/agent/graph.py
GRAPH_NODES = ["check_access", "analyze_request", "retrieve", "consult_history", "generate", "verify",
               "draft_ticket", "prepare_approval", "await_approval", "create_ticket", "finalize"]
GRAPH_EDGES = [("START", "check_access", ""), ("check_access", "analyze_request", "ok"),
               ("check_access", "finalize", "refus"), ("analyze_request", "retrieve", ""),
               ("retrieve", "consult_history", ""), ("consult_history", "generate", ""), ("generate", "verify", ""),
               ("verify", "retrieve", "retry (max 2)"), ("verify", "draft_ticket", "ticket demandé"),
               ("verify", "finalize", "réponse / clarification"), ("draft_ticket", "prepare_approval", ""),
               ("draft_ticket", "finalize", "pas d'équipement"), ("prepare_approval", "await_approval", ""),
               ("await_approval", "prepare_approval", "modifié"), ("await_approval", "create_ticket", "approuvé"),
               ("await_approval", "finalize", "rejeté"), ("create_ticket", "finalize", ""), ("finalize", "END", "")]
TRACE_PREFIX = {"check_access": "check_access", "analyze": "analyze_request", "retrieve": "retrieve",
                "consult_history": "consult_history", "generate": "generate", "verify": "verify",
                "draft_ticket": "draft_ticket", "prepare_approval": "prepare_approval",
                "await_approval": "await_approval", "create_ticket": "create_ticket", "finalize": "finalize"}

MCP_TOOLS = [
    {"outil": "get_equipment_history(equipment_id)", "type": "lecture seule", "permission": "read_history",
     "rôle": "historique des interventions de l'équipement"},
    {"outil": "get_open_tickets(equipment_id)", "type": "lecture seule", "permission": "read_tickets",
     "rôle": "tickets ouverts ou en suivi (évite les doublons)"},
    {"outil": "create_ticket(equipment_id, title, description, approval_token)", "type": "ÉCRITURE",
     "permission": "create_ticket",
     "rôle": "crée le ticket UNIQUEMENT avec un jeton d'approbation humaine lié à l'utilisateur et au contenu "
             "exact ; clé d'idempotence = pas de doublon"},
]


def visited_nodes(trace: list[str]) -> list[str]:
    """Nœuds traversés, dans l'ordre, d'après la trace renvoyée par le graphe."""
    out: list[str] = []
    for line in trace:
        head = line.split(" ", 1)[0].split(":", 1)[0].strip()
        node = TRACE_PREFIX.get(head)
        if node and (not out or out[-1] != node):
            out.append(node)
    return out


def graph_dot(visited: Optional[list[str]] = None) -> str:
    """Graphe au format DOT ; les nœuds traversés par la dernière demande sont colorés."""
    visited = visited or []
    path_edges = set(zip(["START", *visited], [*visited, "END"]))
    lines = ['digraph G {', 'rankdir=TB; node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=11];',
             'START [shape=circle, label="", width=0.25, fillcolor="#333333"];',
             'END [shape=doublecircle, label="", width=0.2, fillcolor="#333333"];']
    for n in GRAPH_NODES:
        color = "#c8e6c9" if n in visited else "#f5f5f5"
        tag = f"\\n(étape {visited.index(n) + 1})" if n in visited else ""
        mcp = "\\n[MCP]" if n in ("consult_history", "create_ticket") else ""
        human = "\\n[validation humaine]" if n == "await_approval" else ""
        lines.append(f'{n} [label="{n}{mcp}{human}{tag}", fillcolor="{color}"];')
    for a, b, label in GRAPH_EDGES:
        on = (a, b) in path_edges
        style = 'color="#2e7d32", penwidth=2.4' if on else 'color="#9e9e9e"'
        lines.append(f'{a} -> {b} [label="{label}", fontsize=9, {style}];')
    lines.append("}")
    return "\n".join(lines)


def inventory(backend, user: dict) -> dict[str, Any]:
    """État actuel + étiquette 1 : ce qui a été extrait du PDF et comment c'est stocké (documents visibles seulement)."""
    from ..indexing.sync import registry_for

    els = [e for e in backend.elements().values() if e.role != "evaluation" and acl.can_view(user, e)]
    visible_docs = sorted({e.document_id for e in els})
    registry = {r["document_id"]: r for r in registry_for(backend.settings).all()}
    docs = []
    for d in visible_docs:
        de = [e for e in els if e.document_id == d]
        reg = registry.get(d, {})
        docs.append({
            "document": d, "révision": de[0].revision, "fichier": de[0].source_file,
            "pages": reg.get("page_count") or max(e.page for e in de),
            "éléments": len(de), **{f"{k}": v for k, v in sorted(Counter(e.element_type for e in de).items())},
            "issus de l'OCR": sum(1 for e in de if e.from_ocr or e.ocr_text),
            "groupes d'accès": ", ".join(de[0].access_groups), "classification": de[0].classification,
            "fiable": de[0].trusted, "mis en quarantaine": sum(1 for e in de if e.security_flags),
        })
    figures = [{"element_id": e.element_id, "document": e.document_id, "page": e.page, "label": e.label,
                "légende": (e.caption or "")[:140], "texte lu (OCR)": (e.ocr_text or "")[:140]}
               for e in els if e.element_type == "figure"]
    tables = [{"document": e.document_id, "page": e.page, "label": e.label,
               "lignes": len(e.table_rows or []), "aperçu": (e.table_rows or [])[:4]}
              for e in els if e.element_type == "table"]
    sample = next((e for e in els if e.element_type == "table"), els[0] if els else None)
    store = backend.agent.retriever.store
    collections = {}
    for kind in ("text", "image"):
        info = store.info(kind)
        collections[kind] = vars(info) if info else None
    return {
        "documents": docs, "figures": figures, "tables": tables,
        "metadonnees_exemple": sample.model_dump(include={
            "element_id", "document_id", "revision", "page", "element_type", "section", "label", "bbox",
            "source_file", "equipment_type", "access_groups", "classification", "trusted", "content_hash",
            "image_path"}) if sample else {},
        "stockage": {"base": store.backend, **backend.agent.retriever.describe(), "collections": collections},
        "registre": [{"document": r["document_id"], "révision": r.get("revision"), "fichier": r.get("source_file"),
                      "empreinte": (r.get("file_hash") or "")[:12], "encodeur texte": r.get("text_embedder"),
                      "encodeur image": r.get("image_embedder"), "éléments": r.get("element_count"),
                      "indexé le": r.get("indexed_at")}
                     for d, r in registry.items() if d in visible_docs],
    }


def explain_search(backend, user: dict, query: str, photo: Optional[bytes], flags: dict) -> dict[str, Any]:
    """Étiquette 2 : la recherche étape par étape (listes par méthode, fusion RRF, reranking, preuves)."""
    cfg = RetrievalConfig(dense=flags.get("dense", True), bm25=flags.get("bm25", True), image=flags.get("image", True),
                          rerank=flags.get("rerank", True), evidence=flags.get("evidence", True))
    r = backend.agent.retriever
    hits, debug = r.search(query, photo=photo, user_groups=user["groups"], config=cfg)
    els = backend.elements()

    def describe(eid: str) -> str:
        e = els.get(eid)
        if e is None:
            return eid
        return f"{e.document_id} p.{e.page} · {e.label or e.element_type}"

    lists = {name: [{"rang": i + 1, "élément": describe(eid)} for i, eid in enumerate(ids[:8])
                    if els.get(eid) is None or acl.can_view(user, els[eid])]
             for name, ids in debug.get("lists", {}).items()}
    final = [{"rang": h.rank, "élément": f"{h.element.document_id} p.{h.element.page} · "
                                        f"{h.element.label or h.element.element_type}",
              "type": h.element.element_type, "score RRF": round(h.score, 4),
              "rangs par méthode": ", ".join(f"{k}:{v}" for k, v in (h.sources or {}).items()),
              "score reranker": h.rerank_score, "extrait": h.element.body()[:160]}
             for h in hits]
    return {"configuration": vars(cfg), "listes": lists, "resultats": final,
            "reranker": debug.get("reranker"), "mode": debug.get("mode"),
            "preuves": debug.get("evidence_notes", []), "ocr_photo": debug.get("photo_ocr"),
            "quarantaine": debug.get("quarantined", []), "latence_s": debug.get("latency_s")}


def mcp_call(backend, token: str, tool: str, equipment_id: str) -> dict:
    """Étiquette 4 : appel RÉEL d'un outil MCP en lecture, avec l'identité de l'utilisateur (revérifiée côté serveur)."""
    import uuid

    client = backend.agent.nodes.tools_factory(token, uuid.uuid4().hex[:12])
    if tool == "get_equipment_history":
        return client.get_equipment_history(equipment_id)
    if tool == "get_open_tickets":
        return client.get_open_tickets(equipment_id)
    raise ValueError("Seuls les outils en lecture sont appelables ici ; create_ticket passe par la validation humaine.")


def mcp_journal(backend, user: dict, limit: int = 30) -> dict:
    """Journal des appels MCP et tickets créés (serveur MCP local) : traçabilité et idempotence."""
    if backend.settings.mcp_transport != "local":
        return {"disponible": False, "raison": "Serveur MCP séparé (HTTP) : journal consultable sur le service MCP."}
    from ..mcp_server.service import MaintenanceService
    from ..security.users import approval_secret, identity_secret

    svc = MaintenanceService(backend.settings.mcp_db_path, identity_secret(backend.settings),
                             approval_secret(backend.settings))
    mine = [r for r in svc.audit_entries(200) if r.get("user_id") == user["user_id"]][:limit]
    tickets = [{**{k: t[k] for k in t if k not in ("description",)},
                "idempotency_key": (t.get("idempotency_key") or "")[:16] + "…"} for t in svc.tickets()]
    return {"disponible": True, "appels": mine, "tickets": tickets}


# --------------------------------------------------------------------------- #
# Étiquette 5 : contrôles de sécurité exécutés en direct
# --------------------------------------------------------------------------- #
def security_checks(backend, token: str, user: dict, text: str) -> dict[str, Any]:
    """Chaque ligne est un contrôle réellement exécuté : « OK » signifie que la protection a joué son rôle."""
    from ..security import injection, users
    from ..security.secrets import check_secrets
    from ..security.tokens import TokenError, issue_approval, ticket_content_hash, verify_approval

    rows: list[dict] = []

    def check(point: str, test: str, ok: bool, detail: str) -> None:
        rows.append({"point": point, "contrôle exécuté": test, "résultat": "OK" if ok else "ÉCHEC", "détail": detail})

    head, payload, sig = token.split(".")
    forged = ".".join([head, payload, sig[:-4] + ("AAAA" if sig[-4:] != "AAAA" else "BBBB")])
    try:
        users.authenticate(backend.settings, forged)
        check("authentification", "jeton JWT falsifié", False, "accepté")
    except TokenError as exc:
        check("authentification", "jeton JWT falsifié", True, f"refusé : {exc}")

    denied = sorted(set(users.ALL_PERMISSIONS) - set(users.permissions_of(user)))
    check("autorisation / RBAC", f"permissions absentes du rôle « {user['role']} »",
          not any(users.can(user, p) for p in denied), "refusées : " + (", ".join(denied) or "aucune"))

    hidden = [e for e in backend.elements().values() if not acl.can_view(user, e)]
    r = backend.agent.retriever
    hits, _ = r.search(text[:200] or "manuel", user_groups=user["groups"])
    check("contrôle d'accès documentaire", "recherche filtrée par groupe",
          all(acl.can_view(user, h.element) for h in hits),
          f"{len(hits)} résultat(s), tous autorisés ; {len(hidden)} élément(s) de l'index masqué(s) pour ce compte")

    findings = injection.scan(text)
    suspicious = injection.is_suspicious(text)
    kept, removed = injection.neutralize(text)
    rows.append({"point": "protection contre prompt injection", "contrôle exécuté": "analyse du texte saisi",
                 "résultat": "BLOQUÉ" if suspicious else "SAIN",
                 "détail": f"risque {injection.risk(findings)} ; règles : "
                           f"{', '.join(sorted({f.rule for f in findings})) or 'aucune'} ; "
                           f"{len(removed)} phrase(s) neutralisée(s), {len(kept)} caractère(s) conservé(s)"})

    # approbation liée au contenu exact : une lettre changée -> refus
    secret = users.approval_secret(backend.settings)
    approval = issue_approval(user["user_id"], ticket_content_hash("SAN-LAB-2000", "Titre", "Texte"), secret, 60)
    try:
        verify_approval(approval, secret, user["user_id"], ticket_content_hash("SAN-LAB-2000", "Titre", "Texte modifié"))
        check("actions sensibles", "ticket modifié après approbation", False, "accepté")
    except TokenError as exc:
        check("actions sensibles", "ticket modifié après approbation", True, f"refusé : {exc}")

    entries = backend.audit.entries(300)
    fields = {k for e in entries for k in e}
    raw = {"question", "answer"} & fields
    check("journalisation minimale", "recherche de contenu brut dans le journal", not raw or backend.settings.log_content,
          f"{len(entries)} événement(s) récents ; champs : métadonnées seulement" if not raw else f"champs bruts : {raw}")
    problems = check_secrets()
    check("gestion des secrets", "secrets présents, assez longs et distincts", not problems,
          "; ".join(problems) or "lus depuis .env ou les secrets Docker, jamais dans le code")

    perms = list(users.ALL_PERMISSIONS)
    rbac = [{"rôle": role, **{p: "oui" if p in allowed else "" for p in perms}}
            for role, allowed in users.ROLE_PERMISSIONS.items()]
    visible = [e for e in backend.elements().values() if acl.can_view(user, e) and e.role != "evaluation"]
    docs = [{"document": d, "groupes autorisés": ", ".join(g), "classification": c, "éléments visibles": n}
            for (d, g, c), n in sorted(Counter(
                (e.document_id, tuple(e.access_groups), e.classification) for e in visible).items())]
    mine = [e for e in entries if e.get("user_id") == user["user_id"] or e.get("user") == user["user_id"]]
    return {"controles": rows, "rbac": rbac, "documents": docs, "journal": mine[-1] if mine else {}}


# --------------------------------------------------------------------------- #
# Étiquette 7 : état réel des services
# --------------------------------------------------------------------------- #
def platform_status(backend) -> dict[str, Any]:
    """Interroge chaque service : « En marche » seulement s'il répond maintenant."""
    import os
    import socket
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import urlparse

    from ..observability.metrics import METRICS

    s = backend.settings
    env = os.environ.get
    pg = urlparse(s.pg_dsn)
    services = [  # (nom, rôle, hôte, port, commande)
        ("API FastAPI", "backend commun à toutes les interfaces", env("MAINTIDOC_API_HOST", "localhost"), 8000, "make api / .\\run.ps1 api"),
        ("Serveur MCP", "historique et tickets", urlparse(s.mcp_url).hostname, urlparse(s.mcp_url).port or 80, "make mcp / .\\run.ps1 mcp"),
        ("Ollama", f"modèle {s.ollama_model}", urlparse(s.ollama_url).hostname, urlparse(s.ollama_url).port or 11434,
         "ollama serve"),
        ("PostgreSQL + PGVector", "vecteurs et métadonnées", pg.hostname, pg.port or 5432, "docker compose up -d postgres"),
        ("MLflow", "suivi des expériences", *_host_port(s.mlflow_uri, 5000), "docker compose up -d mlflow"),
        ("Prometheus", "collecte des métriques et alertes", env("PROMETHEUS_HOST", "localhost"), 9090,
         "docker compose --profile monitoring up -d"),
        ("Grafana", "tableau de bord", env("GRAFANA_HOST", "localhost"), 3000, "docker compose --profile monitoring up -d"),
        ("WhatsApp", "messages et appels", env("WHATSAPP_STATUS_HOST", "localhost"), int(env("WHATSAPP_PORT", "8002")),
         "make whatsapp / .\\run.ps1 whatsapp"),
        ("Gradio", "interface de démonstration", env("GRADIO_STATUS_HOST", "localhost"), 7860, "make gradio / .\\run.ps1 gradio"),
    ]

    def up(host: Optional[str], port: int) -> bool:
        try:
            with socket.create_connection((host or "localhost", port), timeout=1):
                return True
        except OSError:
            return False

    with ThreadPoolExecutor(len(services)) as pool:
        states = list(pool.map(lambda x: up(x[2], x[3]), services))
    mcp_note = {"stdio": "intégré (sous-processus)", "local": "intégré (même processus)"}.get(s.mcp_transport)
    rows = []
    for (name, role, _, port, cmd), ok in zip(services, states):
        state = "En marche" if ok else "Arrêté"
        if name == "Serveur MCP" and not ok and mcp_note:
            state = f"En marche, {mcp_note}"
        rows.append({"service": name, "rôle": role, "port": port, "état": state,
                     "pour le lancer": "" if state != "Arrêté" else cmd})
    interfaces = [
        {"interface": "Application web (Streamlit)", "fonctions": "toutes, dont cette démonstration", "commande": "make app / .\\run.ps1 app"},
        {"interface": "Gradio", "fonctions": "question, photo, sources, validation des tickets", "commande": "make gradio / .\\run.ps1 gradio"},
        {"interface": "Telegram", "fonctions": "question, photo, validation des tickets", "commande": "make telegram / .\\run.ps1 telegram"},
        {"interface": "Discord", "fonctions": "question, photo, validation des tickets", "commande": "make discord / .\\run.ps1 discord"},
        {"interface": "WhatsApp", "fonctions": "question, photo, note vocale, APPEL vocal, validation des tickets",
         "commande": "make whatsapp / .\\run.ps1 whatsapp"},
    ]
    labels = {"maintidoc_requests_total": "requêtes", "maintidoc_access_denied_total": "refus d'accès",
              "maintidoc_injection_detected_total": "injections détectées", "maintidoc_tickets_total": "tickets",
              "maintidoc_llm_calls_total": "appels au modèle", "maintidoc_mcp_calls_total": "appels MCP"}
    activity = [{"indicateur": label, "total": int(sum(METRICS.counters.get(k, {}).values()))}
                for k, label in labels.items()]
    return {"services": rows, "interfaces": interfaces, "activite": activity}


def _host_port(uri: str, default: int) -> tuple[Optional[str], int]:
    from urllib.parse import urlparse

    u = urlparse(uri if uri.startswith("http") else f"http://localhost:{default}")
    return u.hostname, u.port or default
