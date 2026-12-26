"""Étape 7 — backend de l'API (sans serveur web), métriques Prometheus, checkpointer persistant, frontends."""
import pytest

from maintidoc.api.backend import ApiError, Backend
from maintidoc.observability.metrics import METRICS, Registry


@pytest.fixture()
def backend(settings, agent, tmp_path):
    s = settings.__class__(**{**vars(settings), "audit_log_path": tmp_path / "audit.jsonl", "quota_per_minute": 50})
    return Backend(s, agent=agent)


def test_login_ask_decide_flow(backend, maintenance):
    tok = backend.login("tech.amine", "Amine-Demo-2026")["access_token"]
    r = backend.ask(tok, "Que signifie l'alarme AL-01 ?")
    assert r.status == "answered" and r.citations and r.sources
    r = backend.ask(tok, "Alarme AL-01 sur la fabric A : consulte l'historique et prepare un ticket")
    assert r.status == "awaiting_approval"
    r2 = backend.decide(tok, r.thread_id, "approve", r.proposed_action["content_hash"])
    assert r2.status == "ticket_created" and len(maintenance.tickets()) == 1
    events = [e["event"] for e in backend.audit.entries()]
    assert events.count("ask") == 2 and "decision" in events and "login" in events
    raw = backend.settings.audit_log_path.read_text()
    assert "Que signifie" not in raw  # aucun contenu brut journalisé par défaut


def test_rbac_on_endpoints(backend):
    tech = backend.login("tech.amine", "Amine-Demo-2026")["access_token"]
    admin = backend.login("admin.lina", "Lina-Demo-2026")["access_token"]
    sara = backend.login("resp.sara", "Sara-Demo-2026")["access_token"]
    with pytest.raises(ApiError) as e:
        backend.ask(admin, "AL-01 ?")
    assert e.value.status == 403
    with pytest.raises(ApiError) as e:
        backend.audit_entries(tech)
    assert e.value.status == 403
    assert backend.audit_entries(sara)
    with pytest.raises(ApiError) as e:
        backend.ask("faux", "AL-01")
    assert e.value.status == 401
    with pytest.raises(ApiError) as e:
        backend.login("tech.amine", "mauvais")
    assert e.value.status == 401


def test_document_access_control_at_opening(backend):
    tech = backend.login("tech.amine", "Amine-Demo-2026")["access_token"]
    nadia = backend.login("tech.nadia", "Nadia-Demo-2026")["access_token"]
    els = backend.elements()
    fig04 = next(e for e in els.values() if e.label == "FIG-04")
    fig12 = next(e for e in els.values() if e.label == "FIG-12")
    note = next(e for e in els.values() if e.document_id == "DIR-NOTE-003")
    assert backend.figure_path(tech, fig04.element_id).exists()
    for tok, eid in ((tech, fig12.element_id), (nadia, fig04.element_id), (tech, note.element_id)):
        with pytest.raises(ApiError) as e:
            backend.element(tok, eid)
        assert e.value.status == 404  # interdit = introuvable (l'existence n'est pas révélée)
    assert backend.page(tech, "SAN-MAN-001", 5)
    with pytest.raises(ApiError):
        backend.page(tech, "DIR-NOTE-003", 1)


def test_quota_enforced(settings, agent, tmp_path):
    s = settings.__class__(**{**vars(settings), "audit_log_path": tmp_path / "a.jsonl", "quota_per_minute": 2})
    b = Backend(s, agent=agent)
    tok = b.login("tech.amine", "Amine-Demo-2026")["access_token"]
    b.ask(tok, "AL-01 ?")
    b.ask(tok, "AL-02 ?")
    with pytest.raises(ApiError) as e:
        b.ask(tok, "AL-03 ?")
    assert e.value.status == 429


def test_logout_revokes(backend):
    tok = backend.login("resp.sara", "Sara-Demo-2026")["access_token"]
    backend.logout(tok)
    with pytest.raises(ApiError) as e:
        backend.me(tok)
    assert e.value.status == 401


def test_prometheus_metrics(backend, monkeypatch):
    tok = backend.login("resp.sara", "Sara-Demo-2026")["access_token"]
    backend.ask(tok, "Que signifie l'alarme AL-01 ?")
    text = backend.metrics_text(tok, None)
    assert 'maintidoc_requests_total{endpoint="ask",status="answered"}' in text
    assert "maintidoc_request_latency_seconds_bucket" in text and "maintidoc_build_info" in text
    monkeypatch.setenv("MAINTIDOC_METRICS_TOKEN", "collecte-prometheus")
    assert backend.metrics_text(None, "collecte-prometheus")          # Prometheus, sans JWT
    tech = backend.login("tech.amine", "Amine-Demo-2026")["access_token"]
    with pytest.raises(ApiError):
        backend.metrics_text(tech, None)                                # technicien : pas view_metrics


def test_registry_quantiles():
    r = Registry()
    for v in [0.04] * 90 + [3.0] * 10:
        r.observe("lat", v)
    assert r.quantile("lat", 0.5) == 0.05 and r.quantile("lat", 0.95) == 5


def test_persistent_checkpointer_survives_restart(settings, retriever, maintenance, tokens, tmp_path):
    """Une validation en attente survit au redémarrage de l'API (checkpointer SQLite)."""
    from maintidoc.agent.service import AgentService

    s = settings.__class__(**{**vars(settings), "checkpointer": "sqlite",
                              "checkpoint_db_path": tmp_path / "checkpoints.sqlite"})
    tok = tokens["tech.amine"]
    first = AgentService.create(s, retriever=retriever, maintenance=maintenance)
    r = first.ask(tok, "Alarme AL-01 sur la fabric A : consulte l'historique et prepare un ticket")
    assert r.status == "awaiting_approval"
    del first  # « redémarrage »
    second = AgentService.create(s, retriever=retriever, maintenance=maintenance)
    r2 = second.decide(tok, r.thread_id, "approve", content_hash=r.proposed_action["content_hash"])
    assert r2.status == "ticket_created" and len(maintenance.tickets()) == 1


def test_frontend_formatting():
    from frontends.common import format_response

    resp = {"status": "awaiting_approval", "answer": "AL-01 : chemin FC degrade [S1]",
            "citations": [{"document_id": "SAN-MAN-001", "page": 5, "label": "AL-01", "element_id": "x",
                           "source_tag": "S1"}],
            "proposed_action": {"title": "Alerte AL-01 sur Fabric A", "description": "d", "content_hash": "h"},
            "uncertainties": ["u"], "warnings": []}
    text = format_response(resp)
    assert "SAN-MAN-001 p.5" in text and "Alerte AL-01" in text and "approuver" in text.lower()
