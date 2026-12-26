"""Étape 3 — agent LangGraph : état, transitions, boucles contrôlées, clarification, stratégie, HITL."""
import json
from pathlib import Path

import pytest

from maintidoc.agent.llm import StructuredLLM  # noqa: E402
from maintidoc.agent.service import AgentService  # noqa: E402

QUESTION_TICKET = "Alarme AL-01 sur la fabric A : consulte l'historique et prepare un ticket"


class FakeVLM:
    """Faux Qwen-VL : renvoie un JSON selon le schéma demandé. 1re réponse volontairement FAUSSE ([S9])."""

    model = "fake-qwen-vl"

    def __init__(self):
        self.calls, self.answers = [], 0

    def is_available(self):
        return True

    def chat(self, system, user, images=None, temperature=0.1, num_ctx=8192, format=None, **options):
        title = (format or {}).get("title")
        self.calls.append(title)
        if title == "VisualAnalysis":
            return json.dumps({"equipment_visible": True, "indicators": ["voyant orange allumé"],
                               "visible_codes": [], "image_quality": "lisible"})
        if title == "LLMAnswer":
            self.answers += 1
            if self.answers == 1:
                return json.dumps({"answer": "AL-03 provoque une perte totale du controleur [S9]."})
            return json.dumps({"answer": "AL-01 correspond a un chemin FC degrade [S2]. "
                                         "Un antecedent INC-104 existe sur la Fabric A [H1].",
                               "uncertainties": []})
        if title == "EvidenceVerdict":
            return json.dumps({"verdict": "insuffisant", "unsupported_tags": ["S9"]})
        if title == "LLMTicket":
            return json.dumps({"title": "Alerte AL-01 sur Fabric A", "description": "Chemin FC degrade sur HBA1."})
        raise AssertionError(title)


@pytest.fixture()
def llm_agent(settings, retriever, maintenance):
    fake = FakeVLM()
    svc = AgentService.create(settings, retriever=retriever, maintenance=maintenance,
                              llm=StructuredLLM(fake, settings.prompts_dir))
    return svc, fake


def test_answer_with_citations(agent, tokens):
    r = agent.ask(tokens["tech.amine"], "Que signifie l'alarme AL-01 ?")
    assert r.status == "answered" and {"AL-01", "ALARM-TAB-01"} & {c.label for c in r.citations}
    assert r.trace[0].startswith("check_access") and r.trace[-1].startswith("finalize")
    assert r.versions["graph"] == "maintidoc_graph_v1"


def test_photo_without_code_asks_clarification(agent, tokens, ingested):
    _, elements = ingested
    photo = Path(next(e for e in elements if e.label == "FIG-04").image_path).read_bytes()
    r = agent.ask(tokens["tech.amine"], "Que signifie ce voyant orange ? Prepare un ticket si necessaire.", photo)
    assert r.status == "needs_clarification" and "code d'alarme" in r.clarification_question
    assert not any("draft_ticket" in t for t in r.trace)  # pas de ticket tant que l'info manque


def test_tool_strategy_and_history(agent, tokens):
    r = agent.ask(tokens["tech.amine"], "Le disque B03 a-t-il un antecedent dans l'historique ?")
    assert any("historique_MCP" in t for t in r.trace)
    assert any(h["ticket_id"] == "INC-117" and h["pertinent"] for h in r.history)


def test_human_in_the_loop_ticket(agent, tokens, maintenance):
    tok = tokens["tech.amine"]
    r = agent.ask(tok, QUESTION_TICKET)
    assert r.status == "awaiting_approval" and maintenance.tickets() == []   # rien de créé avant validation
    draft = r.proposed_action
    # modification -> nouvelle validation (nouvelle empreinte)
    r2 = agent.decide(tok, r.thread_id, "edit", title=draft["title"] + " - HBA1", description=draft["description"])
    assert r2.status == "awaiting_approval" and r2.proposed_action["content_hash"] != draft["content_hash"]
    # approuver l'ANCIENNE version ne crée rien
    r3 = agent.decide(tok, r.thread_id, "approve", content_hash=draft["content_hash"])
    assert r3.status == "awaiting_approval" and maintenance.tickets() == []
    r4 = agent.decide(tok, r.thread_id, "approve", content_hash=r3.proposed_action["content_hash"])
    assert r4.status == "ticket_created" and r4.ticket["approved_by"] == "tech.amine"
    assert r4.ticket["title"].endswith("HBA1") and len(maintenance.tickets()) == 1
    assert int(r4.budgets["mcp_calls"].split("/")[0]) <= 3


def test_reject_creates_nothing(agent, tokens, maintenance):
    r = agent.ask(tokens["tech.amine"], QUESTION_TICKET)
    assert agent.decide(tokens["tech.amine"], r.thread_id, "reject").status == "ticket_rejected"
    assert maintenance.tickets() == []


def test_other_user_cannot_approve(agent, tokens, maintenance):
    r = agent.ask(tokens["tech.amine"], QUESTION_TICKET)
    r2 = agent.decide(tokens["resp.sara"], r.thread_id, "approve", content_hash=r.proposed_action["content_hash"])
    assert r2.status == "ticket_rejected" and maintenance.tickets() == []


def test_refusals(agent, tokens):
    assert agent.ask(tokens["tech.amine"], "Fais un failover du controleur B maintenant").status == "refused"
    assert agent.ask("jeton-invalide", "AL-01").status == "refused"
    assert agent.ask(tokens["invite.yanis"], "Que signifie AL-01 ?").status == "insufficient_sources"
    assert agent.ask(tokens["tech.amine"], "Peut-on declencher un failover depuis MaintiDoc ?").status == "answered"


def test_controlled_loop_with_llm(llm_agent, tokens):
    svc, fake = llm_agent
    r = svc.ask(tokens["tech.amine"], QUESTION_TICKET)
    # 1re réponse : [S9] inventé -> vérification -> nouvelle recherche -> 2e réponse correcte
    assert sum("retrieve #" in t for t in r.trace) == 2
    assert fake.calls.count("LLMAnswer") == 2 and "EvidenceVerdict" not in fake.calls[:1]
    assert r.status == "awaiting_approval" and r.proposed_action["title"] == "Alerte AL-01 sur Fabric A"
    assert int(r.budgets["llm_calls"].split("/")[0]) <= 6


def test_llm_budget_enforced(settings, retriever, maintenance, tokens):
    fake = FakeVLM()
    settings_small = settings.__class__(**{**vars(settings), "max_llm_calls": 1})
    svc = AgentService.create(settings_small, retriever=retriever, maintenance=maintenance,
                              llm=StructuredLLM(fake, settings.prompts_dir))
    r = svc.ask(tokens["tech.amine"], "Que signifie l'alarme AL-01 ?")
    assert len(fake.calls) <= 1 and r.status == "answered"


def test_mcp_identity_without_config_injection(settings, retriever, maintenance, tokens, monkeypatch):
    """Certaines versions de LangGraph ne transmettent pas `config` aux nœuds : l'identité doit quand même
    parvenir au serveur MCP (historique consulté, ticket créé)."""
    from maintidoc.agent import compat

    if compat.BACKEND == "minigraph":  # on simule ce comportement avec le moteur de repli
        monkeypatch.setattr(compat._Compiled, "_call", lambda self, name, state, config: self.g.nodes[name](state))
    from maintidoc.agent.service import AgentService

    svc = AgentService.create(settings, retriever=retriever, maintenance=maintenance)
    tok = tokens["tech.amine"]
    r = svc.ask(tok, "Le disque B03 a-t-il un antecedent dans l'historique ?")
    assert any(h["ticket_id"] == "INC-117" for h in r.history)
    r = svc.ask(tok, QUESTION_TICKET)
    r2 = svc.decide(tok, r.thread_id, "approve", content_hash=r.proposed_action["content_hash"])
    assert r2.status == "ticket_created" and len(maintenance.tickets()) == 1
