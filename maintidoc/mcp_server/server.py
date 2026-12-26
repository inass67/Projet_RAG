"""Serveur MCP « maintidoc-maintenance » (SDK officiel Model Context Protocol : FastMCP 1.x / MCPServer 2.x).

Outils exposés (signatures du sujet, section 6) :
    get_equipment_history(equipment_id)
    get_open_tickets(equipment_id)
    create_ticket(equipment_id, title, description, approval_token)

Identité de l'appelant — VÉRIFIÉE à chaque appel par le serveur (le client ne peut pas se déclarer responsable) :
  - transport stdio : variable MAINTIDOC_MCP_IDENTITY transmise au sous-processus ;
  - transport HTTP  : en-tête « Authorization: Bearer <JWT> » de CHAQUE requête (service séparé en Docker).
Le paramètre ctx (Context) est injecté par le SDK : il n'apparaît pas dans le schéma des outils.

Lancement :
    python -m maintidoc.mcp_server.server                 # stdio (lancé par l'agent)
    python -m maintidoc.mcp_server.server --http          # HTTP « streamable » sur :8765/mcp (Docker, MCP Inspector)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

try:  # SDK MCP 1.x
    from mcp.server.fastmcp import Context, FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError as SdkToolError
    SDK = 1
except ImportError:  # SDK MCP 2.x : FastMCP a été renommé MCPServer
    from mcp.server.mcpserver import Context, MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError as SdkToolError
    SDK = 2

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from maintidoc.config import get_settings  # noqa: E402
from maintidoc.mcp_server.service import MaintenanceService, ToolError  # noqa: E402
from maintidoc.security.users import approval_secret, identity_secret  # noqa: E402

settings = get_settings()
service = MaintenanceService(settings.mcp_db_path, identity_secret(settings), approval_secret(settings))
mcp = _Server("maintidoc-maintenance")


def _headers(ctx: Optional[Context]) -> dict:
    if ctx is None:
        return {}
    try:
        h = getattr(ctx, "headers", None)  # SDK 2.x
        if h is None:  # SDK 1.x : requête Starlette
            req = getattr(ctx.request_context, "request", None)
            h = getattr(req, "headers", None)
        return {k.lower(): v for k, v in dict(h or {}).items()}
    except Exception:  # pas de contexte de requête (stdio)
        return {}


def _identity(ctx: Optional[Context] = None) -> str:
    auth = _headers(ctx).get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    token = os.environ.get("MAINTIDOC_MCP_IDENTITY", "")
    if not token:
        raise ToolError("Accès refusé : aucune identité fournie au serveur MCP")
    return token


def _request_id(ctx: Optional[Context] = None) -> Optional[str]:
    return _headers(ctx).get("x-request-id") or os.environ.get("MAINTIDOC_MCP_REQUEST_ID")


# Un refus métier (identité, rôle, groupe, approbation) devient une erreur d'outil ANTICIPÉE du SDK : son message
# est transmis au client (« Accès refusé : ... »). Toute autre exception reste masquée (aucune fuite d'information).
@mcp.tool()
def get_equipment_history(equipment_id: str, ctx: Context) -> dict:
    """Historique des interventions d'un équipement (lecture seule)."""
    try:
        return service.get_equipment_history(_identity(ctx), equipment_id, _request_id(ctx))
    except ToolError as exc:
        raise SdkToolError(str(exc)) from None


@mcp.tool()
def get_open_tickets(equipment_id: str, ctx: Context) -> dict:
    """Tickets ouverts ou en suivi pour un équipement (lecture seule)."""
    try:
        return service.get_open_tickets(_identity(ctx), equipment_id, _request_id(ctx))
    except ToolError as exc:
        raise SdkToolError(str(exc)) from None


@mcp.tool()
def create_ticket(equipment_id: str, title: str, description: str, approval_token: str, ctx: Context) -> dict:
    """Crée un ticket. Exige un jeton d'approbation humaine lié à l'utilisateur et au contenu exact."""
    try:
        return service.create_ticket(_identity(ctx), equipment_id, title, description, approval_token,
                                     _request_id(ctx))
    except ToolError as exc:
        raise SdkToolError(str(exc)) from None


def run_http() -> None:
    host = os.environ.get("MAINTIDOC_MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MAINTIDOC_MCP_PORT", "8765"))
    allowed = [h for h in os.environ.get("MAINTIDOC_MCP_ALLOWED_HOSTS", "").split(",") if h]
    if SDK == 1:
        mcp.settings.host, mcp.settings.port = host, port
        mcp.run(transport="streamable-http")
        return
    kwargs: dict = {"host": host, "port": port}
    if allowed:  # protection DNS rebinding : seuls les noms de service attendus (ex. mcp:8765 en Docker)
        from mcp.server.transport_security import TransportSecuritySettings

        kwargs["transport_security"] = TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=allowed, allowed_origins=[])
    mcp.run(transport="streamable-http", **kwargs)


if __name__ == "__main__":
    if "--http" in sys.argv:
        run_http()
    else:
        mcp.run(transport="stdio")
