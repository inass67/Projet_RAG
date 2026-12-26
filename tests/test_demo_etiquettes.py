"""Onglet « Étiquettes (démonstration) » : vues État actuel → 4 sur les vrais composants, mêmes contrôles d'accès."""
import pytest

from maintidoc.api.backend import ApiError, Backend
from maintidoc.api.demo import GRAPH_NODES, graph_dot, visited_nodes


@pytest.fixture()
def backend(settings, agent, tmp_path):
    s = settings.__class__(**{**vars(settings), "audit_log_path": tmp_path / "audit.jsonl", "quota_per_minute": 50})
    return Backend(s, agent=agent)


def _tok(b, user, pwd):
    return b.login(user, pwd)["access_token"]


def test_inventory_etat_actuel_et_stockage(backend):
    amine = _tok(backend, "tech.amine", "Amine-Demo-2026")
    inv = backend.demo_inventory(amine)
    docs = {d["document"]: d for d in inv["documents"]}
    assert "SAN-MAN-001" in docs and docs["SAN-MAN-001"]["figure"] >= 5 and docs["SAN-MAN-001"]["table"] >= 1
    assert "DIR-NOTE-003" not in docs  # note confidentielle (groupe direction) : invisible pour un technicien
    assert {"text", "image"} <= set(inv["stockage"]["collections"])  # index textuel et visuel séparés
    meta = inv["metadonnees_exemple"]
    assert {"document_id", "page", "revision", "access_groups", "content_hash"} <= set(meta)
    assert inv["registre"] and all(r["document"] in docs for r in inv["registre"])
    invite = _tok(backend, "invite.yanis", "Yanis-Demo-2026")
    with pytest.raises(ApiError) as e:
        backend.demo_inventory(invite)
    assert e.value.status == 403


def test_search_step_by_step(backend):
    amine = _tok(backend, "tech.amine", "Amine-Demo-2026")
    res = backend.demo_search(amine, "Que signifie l'alarme AL-01 ?", None, {})
    assert {"dense", "bm25"} <= set(res["listes"]) and res["resultats"]
    assert res["resultats"][0]["score reranker"] is not None
    base = backend.demo_search(amine, "Que signifie l'alarme AL-01 ?", None,
                               {"bm25": False, "rerank": False, "evidence": False})
    assert "bm25" not in base["listes"] and base["reranker"] == "aucun"


def test_graph_path_and_mcp(backend):
    amine = _tok(backend, "tech.amine", "Amine-Demo-2026")
    r = backend.ask(amine, "Alarme AL-01 sur la fabric A : consulte l'historique et prepare un ticket")
    path = visited_nodes(r.trace)
    assert path[:3] == ["check_access", "analyze_request", "retrieve"] and "draft_ticket" in path
    dot = graph_dot(path)
    assert all(n in dot for n in GRAPH_NODES) and "#c8e6c9" in dot
    hist = backend.demo_mcp(amine, "get_equipment_history", "SAN-LAB-2000")
    assert any(isinstance(v, list) and v for v in hist.values())
    with pytest.raises(ApiError):  # écriture interdite hors validation humaine
        backend.demo_mcp(amine, "create_ticket", "SAN-LAB-2000")
    with pytest.raises(ApiError):  # le serveur MCP refuse un équipement hors des groupes de l'utilisateur
        backend.demo_mcp(amine, "get_equipment_history", "SW-FC-200-A")
    journal = backend.demo_mcp_journal(amine)
    assert journal["disponible"] and all(a["user_id"] == "tech.amine" for a in journal["appels"])
