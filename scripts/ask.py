"""Poser une question à l'AGENT MaintiDoc en ligne de commande (étapes 3 et 4).

Usage :
    python scripts/ask.py "Que signifie l'alarme AL-01 ?"
    python scripts/ask.py "Que signifie ce voyant orange ?" --photo photo.png
    python scripts/ask.py "Alarme AL-01 sur la fabric A : consulte l'historique et prépare un ticket"
    python scripts/ask.py "..." --user invite.yanis          # utilisateur sans droits
    python scripts/ask.py "..." --simple                     # chaîne RAG simple (État actuel), sans agent
Si un ticket est proposé, le terminal demande la validation humaine : [a]pprouver, [m]odifier, [r]ejeter.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from maintidoc.config import get_settings  # noqa: E402
from maintidoc.security.users import DEMO_USERS, demo_token  # noqa: E402


def show(r) -> None:
    print(f"\n=== Statut : {r.status}")
    print(r.answer)
    if r.clarification_question:
        print(f"\n❓ Clarification : {r.clarification_question}")
    if r.citations:
        print("\n=== Sources citées")
        for c in r.citations:
            print(f"  [{c.source_tag}] {c.document_id} p.{c.page} — {c.label}")
    for u in r.uncertainties:
        print(f"  ~ incertitude : {u}")
    if r.history:
        print("\n=== Historique (MCP)")
        for h in r.history:
            print(f"  {h.get('ticket_id')} {h.get('date')} {h.get('asset') or ''} — {h.get('observation') or h.get('title')}"
                  f"{'  ← pertinent' if h.get('pertinent') else ''}")
    if r.ticket:
        print(f"\n✅ Ticket créé : {r.ticket['ticket_id']} — {r.ticket['title']} (approuvé par {r.ticket['approved_by']})"
              f"{' [doublon évité]' if r.ticket.get('duplicate') else ''}")
    print("\n=== Trace du graphe")
    for t in r.trace:
        print("  -", t)
    print("Budgets :", r.budgets)
    for w in r.warnings:
        print("[ATTENTION]", w)


def main() -> None:
    p = argparse.ArgumentParser(description="Question à l'agent MaintiDoc")
    p.add_argument("question")
    p.add_argument("--photo", type=Path)
    p.add_argument("--user", default="tech.amine", choices=list(DEMO_USERS))
    p.add_argument("--simple", action="store_true")
    a = p.parse_args()
    settings = get_settings()
    photo = a.photo.read_bytes() if a.photo else None

    if a.simple:
        from maintidoc.pipeline import MaintiDoc

        ans, _ = MaintiDoc(settings).ask(a.question, photo=photo)
        print(ans.answer)
        for c in ans.citations:
            print(f"  [{c.source_tag}] {c.document_id} p.{c.page} — {c.label}")
        return

    from maintidoc.agent.service import AgentService

    svc = AgentService.create(settings)
    token = demo_token(settings, a.user)
    r = svc.ask(token, a.question, photo)
    while r.status == "awaiting_approval":
        d = r.proposed_action
        print("\n==================== VALIDATION HUMAINE REQUISE ====================")
        print(f"Équipement : {d['equipment_id']}\nTitre      : {d['title']}\nDescription:\n{d['description']}")
        print(f"Preuves    : {', '.join(d['evidence'])}")
        if d.get("similar_open_tickets"):
            print(f"⚠ Tickets ouverts similaires : {d['similar_open_tickets']}")
        choice = input("\n[a]pprouver / [m]odifier le titre / [r]ejeter ? ").strip().lower()
        if choice == "a":
            r = svc.decide(token, r.thread_id, "approve", content_hash=d["content_hash"])
        elif choice == "m":
            title = input("Nouveau titre : ").strip() or d["title"]
            r = svc.decide(token, r.thread_id, "edit", title=title, description=d["description"])
        else:
            r = svc.decide(token, r.thread_id, "reject")
    show(r)


if __name__ == "__main__":
    main()
