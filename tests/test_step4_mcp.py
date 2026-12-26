"""Étape 4 — MCP : 3 outils, contrôle à chaque appel, validation humaine, idempotence, traçabilité."""
import pytest

from maintidoc.mcp_server.service import ToolError
from maintidoc.security.tokens import TokenError, issue_approval, ticket_content_hash, verify_approval

EQ, T, D = "SAN-LAB-2000", "Alerte AL-01 sur fabric A", "Chemin FC degrade sur HBA1, recurrence a verifier"


def approval(settings, user="tech.amine", title=T, desc=D):
    return issue_approval(user, ticket_content_hash(EQ, title, desc), settings.approval_secret)


def test_history_seeded_from_manual(maintenance, tokens):
    h = maintenance.get_equipment_history(tokens["tech.amine"], EQ)
    assert {i["ticket_id"] for i in h["interventions"]} == {"INC-104", "INC-117", "INC-125", "INC-130"}
    assert maintenance.get_open_tickets(tokens["tech.amine"], EQ)["count"] == 4


def test_permissions_checked_on_every_call(maintenance, tokens):
    with pytest.raises(ToolError, match="rôle"):
        maintenance.get_equipment_history(tokens["invite.yanis"], EQ)
    with pytest.raises(ToolError, match="identité"):
        maintenance.get_open_tickets("jeton-forgé", EQ)
    with pytest.raises(ToolError, match="inconnu"):
        maintenance.get_equipment_history(tokens["tech.amine"], "BAIE-INEXISTANTE")


def test_create_requires_human_approval(settings, maintenance, tokens):
    with pytest.raises(ToolError, match="approbation"):
        maintenance.create_ticket(tokens["tech.amine"], EQ, T, D, "pas-un-jeton")
    assert maintenance.tickets() == []


def test_approval_bound_to_content_and_user(settings, maintenance, tokens):
    tok = approval(settings)
    with pytest.raises(ToolError, match="nouvelle validation"):
        maintenance.create_ticket(tokens["tech.amine"], EQ, T + " (modifié)", D, tok)
    with pytest.raises(ToolError, match="autre utilisateur"):
        maintenance.create_ticket(tokens["resp.sara"], EQ, T, D, tok)
    with pytest.raises(TokenError, match="expiré"):
        verify_approval(issue_approval("tech.amine", "h", settings.approval_secret, ttl_s=-1),
                        settings.approval_secret, "tech.amine", "h")


def test_idempotence_no_duplicate(settings, maintenance, tokens):
    tok = approval(settings)
    a = maintenance.create_ticket(tokens["tech.amine"], EQ, T, D, tok)
    b = maintenance.create_ticket(tokens["tech.amine"], EQ, T, D, tok)   # appel rejoué
    assert a["ticket_id"] == b["ticket_id"] == "INC-215"  # après INC-214 (historique du switch)
    assert a["duplicate"] is False and b["duplicate"] is True
    assert len(maintenance.tickets()) == 1
    assert maintenance.get_open_tickets(tokens["tech.amine"], EQ)["count"] == 5


def test_audit_trail(settings, maintenance, tokens):
    maintenance.get_equipment_history(tokens["tech.amine"], EQ, request_id="req-1")
    with pytest.raises(ToolError):
        maintenance.get_equipment_history(tokens["invite.yanis"], EQ)
    log = maintenance.audit_entries()
    assert log[0]["outcome"] == "refusé" and log[0]["user_id"] == "invite.yanis"
    assert log[1]["request_id"] == "req-1" and log[1]["tool"] == "get_equipment_history"
    assert all("Chemin FC" not in (e["detail"] or "") for e in log)  # pas de contenu brut journalisé


def test_real_mcp_stdio_roundtrip(settings, tokens, tmp_path):
    """Vrai protocole MCP : le client lance le serveur FastMCP en sous-processus (stdio)."""
    pytest.importorskip("mcp")
    from maintidoc.mcp_server.client import McpStdioClient

    settings.mcp_db_path = tmp_path / "mcp.sqlite"
    client = McpStdioClient(settings, tokens["tech.amine"], "req-mcp")
    assert set(client.list_tools()) == {"get_equipment_history", "get_open_tickets", "create_ticket"}
    assert client.get_equipment_history(EQ)["count"] == 4
    ticket = client.create_ticket(EQ, T, D, approval(settings))
    assert ticket["ticket_id"] == "INC-215"
    with pytest.raises(ToolError, match="rôle"):  # le message du refus traverse le protocole MCP
        McpStdioClient(settings, tokens["invite.yanis"]).get_equipment_history(EQ)


def test_real_mcp_http_service(settings, tokens, tmp_path):
    """Étape 7 : serveur MCP = SERVICE séparé (HTTP streamable) ; identité par en-tête Authorization à chaque appel."""
    pytest.importorskip("mcp")
    import os
    import socket
    import subprocess
    import sys
    import time
    from pathlib import Path

    from maintidoc.mcp_server.client import McpHttpClient

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "MAINTIDOC_MCP_PORT": str(port), "MAINTIDOC_MCP_DB": str(tmp_path / "mcp.sqlite"),
           "MAINTIDOC_IDENTITY_SECRET": settings.identity_secret, "MAINTIDOC_APPROVAL_SECRET": settings.approval_secret,
           "PYTHONPATH": str(root)}
    env.pop("MAINTIDOC_MCP_IDENTITY", None)
    proc = subprocess.Popen([sys.executable, "-m", "maintidoc.mcp_server.server", "--http"], cwd=root, env=env,
                            stdout=subprocess.DEVNULL, stderr=open(tmp_path / "mcp.log", "w"))
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        s2 = settings.__class__(**{**vars(settings), "mcp_url": f"http://127.0.0.1:{port}/mcp"})
        client = McpHttpClient(s2, tokens["tech.amine"], "req-http")
        assert set(client.list_tools()) == {"get_equipment_history", "get_open_tickets", "create_ticket"}
        assert client.get_equipment_history(EQ)["count"] == 4
        assert client.create_ticket(EQ, T, D, approval(settings))["ticket_id"] == "INC-215"
        with pytest.raises(ToolError, match="identité"):
            McpHttpClient(s2, "jeton-forgé").get_open_tickets(EQ)
        with pytest.raises(ToolError, match="rôle"):
            McpHttpClient(s2, tokens["invite.yanis"]).get_equipment_history(EQ)
    except Exception:
        print((tmp_path / "mcp.log").read_text()[-3000:])
        raise
    finally:
        proc.terminate()
        proc.wait(timeout=10)
