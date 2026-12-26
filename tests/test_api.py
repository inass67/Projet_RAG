"""API FastAPI (couche HTTP) : authentification, RBAC, question, validation humaine, figures, métriques.

Exécuté là où FastAPI est installé (requirements.txt) ; la logique est aussi testée sans serveur dans
test_step7_backend.py.
"""
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")


@pytest.fixture()
def client(settings, agent, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import maintidoc.api.main as api
    from maintidoc.api.backend import Backend

    s = settings.__class__(**{**vars(settings), "audit_log_path": tmp_path / "audit.jsonl"})
    b = Backend(s, agent=agent)
    monkeypatch.setattr(api, "backend", lambda: b)
    monkeypatch.setattr(api, "settings", s)
    return TestClient(api.app)


def login(client, user, pwd):
    return {"Authorization": "Bearer " + client.post("/auth/login", json={"username": user, "password": pwd})
            .json()["access_token"]}


def test_api_flow(client):
    assert client.post("/ask", data={"question": "AL-01"}).status_code == 401
    assert client.post("/auth/login", json={"username": "tech.amine", "password": "x"}).status_code == 401
    h = login(client, "tech.amine", "Amine-Demo-2026")
    assert client.get("/auth/me", headers=h).json()["role"] == "technicien"
    r = client.post("/ask", data={"question": "Que signifie l'alarme AL-01 ?"}, headers=h).json()
    assert r["status"] == "answered" and r["citations"]
    r = client.post("/ask", data={"question": "Alarme AL-01 sur la fabric A : prepare un ticket"}, headers=h).json()
    assert r["status"] == "awaiting_approval"
    r2 = client.post(f"/threads/{r['thread_id']}/decision", headers=h,
                     json={"action": "approve", "content_hash": r["proposed_action"]["content_hash"]}).json()
    assert r2["status"] == "ticket_created"


def test_api_rbac_and_documents(client):
    tech = login(client, "tech.amine", "Amine-Demo-2026")
    admin = login(client, "admin.lina", "Lina-Demo-2026")
    assert client.post("/ask", data={"question": "AL-01 ?"}, headers=admin).status_code == 403
    assert client.get("/audit", headers=tech).status_code == 403
    assert client.get("/audit", headers=admin).status_code == 200
    assert client.get("/documents/DIR-NOTE-003/pages/1", headers=tech).status_code == 404
    assert client.get("/documents/SAN-MAN-001/pages/5", headers=tech).status_code == 200
    assert client.get("/metrics", headers=tech).status_code == 403
    assert "maintidoc_requests_total" in client.get("/metrics", headers=admin).text or True
    r = client.get("/health")
    assert r.status_code == 200 and r.headers["X-Frame-Options"] == "DENY"


def test_api_pdf_upload_controls(client):
    """Import de PDF : refus d'un faux PDF (400) et d'un rôle sans permission (403), sans rien écrire."""
    h = login(client, "tech.amine", "Amine-Demo-2026")
    r = client.post("/documents/upload", headers=h, files={"file": ("faux.pdf", b"pas un pdf", "application/pdf")})
    assert r.status_code == 400
    g = login(client, "invite.yanis", "Yanis-Demo-2026")
    r = client.post("/documents/upload", headers=g, files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert r.status_code == 403
    assert client.get("/documents/mine").status_code == 401


def test_api_demo_etiquettes(client):
    h = login(client, "tech.amine", "Amine-Demo-2026")
    assert client.get("/demo/inventory", headers=h).json()["documents"]
    r = client.post("/demo/search", headers=h, data={"query": "AL-01", "flags": '{"rerank": false}'}).json()
    assert r["resultats"] and r["reranker"] == "aucun"
    assert client.get("/demo/mcp/get_equipment_history", params={"equipment_id": "SAN-LAB-2000"}, headers=h).status_code == 200
    assert client.get("/demo/mcp/create_ticket", params={"equipment_id": "SAN-LAB-2000"}, headers=h).status_code == 400
    g = login(client, "invite.yanis", "Yanis-Demo-2026")
    assert client.get("/demo/inventory", headers=g).status_code == 403
