"""Clients des outils de maintenance utilisés par l'agent.

  - McpStdioClient : VRAI client MCP (SDK officiel). Il lance le serveur MCP comme sous-processus
    (transport stdio), ouvre une ClientSession, appelle l'outil, puis ferme la session.
    L'identité de l'utilisateur est transmise au serveur, qui la vérifie lui-même.
  - LocalToolsClient : appelle directement le service (tests unitaires, notebook) — mêmes contrôles.
Les deux exposent exactement les 3 outils du sujet.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from ..config import Settings
from ..security.users import approval_secret, identity_secret
from .service import MaintenanceService, ToolError

ROOT = Path(__file__).resolve().parents[2]


class ToolsClient:
    transport = "abstract"

    def get_equipment_history(self, equipment_id: str) -> dict: ...
    def get_open_tickets(self, equipment_id: str) -> dict: ...
    def create_ticket(self, equipment_id: str, title: str, description: str, approval_token: str) -> dict: ...


class LocalToolsClient(ToolsClient):
    transport = "local"

    def __init__(self, service: MaintenanceService, identity_token: str, request_id: Optional[str] = None) -> None:
        self.service, self.token, self.request_id = service, identity_token, request_id

    def get_equipment_history(self, equipment_id: str) -> dict:
        return self.service.get_equipment_history(self.token, equipment_id, self.request_id)

    def get_open_tickets(self, equipment_id: str) -> dict:
        return self.service.get_open_tickets(self.token, equipment_id, self.request_id)

    def create_ticket(self, equipment_id: str, title: str, description: str, approval_token: str) -> dict:
        return self.service.create_ticket(self.token, equipment_id, title, description, approval_token, self.request_id)


def _run(coro):
    """Exécute une coroutine même si une boucle asyncio tourne déjà (Jupyter, FastAPI)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    result: dict[str, Any] = {}

    def target() -> None:
        try:
            result["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - relayé à l'appelant
            result["error"] = exc

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if "error" in result:
        raise result["error"]
    return result["value"]


class McpStdioClient(ToolsClient):
    transport = "mcp-stdio"

    def __init__(self, settings: Settings, identity_token: str, request_id: Optional[str] = None) -> None:
        self.settings, self.token, self.request_id = settings, identity_token, request_id

    def _env(self) -> dict[str, str]:
        # Le SDK MCP ne transmet au serveur qu'un environnement MINIMAL : on passe explicitement le nécessaire.
        env = {
            "MAINTIDOC_MCP_IDENTITY": self.token,
            "MAINTIDOC_MCP_REQUEST_ID": self.request_id or "",
            "MAINTIDOC_IDENTITY_SECRET": identity_secret(self.settings),
            "MAINTIDOC_APPROVAL_SECRET": approval_secret(self.settings),
            "MAINTIDOC_MCP_DB": str(self.settings.mcp_db_path),
            "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            "PYTHONIOENCODING": "utf-8",
        }
        for key in ("SYSTEMROOT", "PATH", "TEMP", "TMP"):  # requis sous Windows
            if key in os.environ:
                env[key] = os.environ[key]
        return env

    async def _call(self, tool: str, arguments: dict) -> dict:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=sys.executable, args=["-m", "maintidoc.mcp_server.server"],
                                       env=self._env(), cwd=str(ROOT))
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, arguments)
        return _result_to_dict(result, tool)

    def list_tools(self) -> list[str]:
        async def go():
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client

            params = StdioServerParameters(command=sys.executable, args=["-m", "maintidoc.mcp_server.server"],
                                           env=self._env(), cwd=str(ROOT))
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return [t.name for t in (await session.list_tools()).tools]
        return _run(go())

    def get_equipment_history(self, equipment_id: str) -> dict:
        return _run(self._call("get_equipment_history", {"equipment_id": equipment_id}))

    def get_open_tickets(self, equipment_id: str) -> dict:
        return _run(self._call("get_open_tickets", {"equipment_id": equipment_id}))

    def create_ticket(self, equipment_id: str, title: str, description: str, approval_token: str) -> dict:
        return _run(self._call("create_ticket", {"equipment_id": equipment_id, "title": title,
                                                  "description": description, "approval_token": approval_token}))


def _result_to_dict(result, tool: str) -> dict:
    text = "\n".join(getattr(c, "text", "") for c in result.content)
    is_error = getattr(result, "is_error", None)          # SDK 2.x
    if is_error is None:
        is_error = getattr(result, "isError", False)      # SDK 1.x
    if is_error:
        raise ToolError(text or f"Erreur de l'outil {tool}")
    structured = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and structured:
        return structured.get("result", structured) if set(structured) == {"result"} else structured
    return json.loads(text)


class McpHttpClient(ToolsClient):
    """Client MCP sur HTTP « streamable » : le serveur MCP est un SERVICE séparé (Docker Compose, étape 7).

    L'identité (JWT) part dans l'en-tête Authorization de chaque requête ; le serveur la vérifie à chaque appel."""

    transport = "mcp-http"

    def __init__(self, settings: Settings, identity_token: str, request_id: Optional[str] = None) -> None:
        self.url, self.token, self.request_id = settings.mcp_url, identity_token, request_id

    def _headers(self) -> dict[str, str]:
        if not (self.token or "").isascii():  # un JWT est toujours ASCII : tout autre jeton est invalide
            raise ToolError("Accès refusé : identité invalide (jeton mal formé)")
        return {"Authorization": f"Bearer {self.token}", "X-Request-Id": self.request_id or ""}

    def _transport(self):
        try:  # SDK 2.x
            from mcp.client.streamable_http import streamable_http_client
            import httpx2

            return streamable_http_client(self.url, http_client=httpx2.AsyncClient(headers=self._headers(),
                                                                                   timeout=30.0))
        except ImportError:  # SDK 1.x
            from mcp.client.streamable_http import streamablehttp_client

            return streamablehttp_client(self.url, headers=self._headers())

    async def _session_call(self, fn):
        from mcp import ClientSession

        async with self._transport() as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                return await fn(session)

    def _call(self, tool: str, arguments: dict) -> dict:
        async def go(session):
            return await session.call_tool(tool, arguments)
        # interprétation HORS de la session asynchrone : un refus reste une ToolError simple
        return _result_to_dict(_run(self._session_call(go)), tool)

    def list_tools(self) -> list[str]:
        async def go(session):
            return [t.name for t in (await session.list_tools()).tools]
        return _run(self._session_call(go))

    def get_equipment_history(self, equipment_id: str) -> dict:
        return self._call("get_equipment_history", {"equipment_id": equipment_id})

    def get_open_tickets(self, equipment_id: str) -> dict:
        return self._call("get_open_tickets", {"equipment_id": equipment_id})

    def create_ticket(self, equipment_id: str, title: str, description: str, approval_token: str) -> dict:
        return self._call("create_ticket", {"equipment_id": equipment_id, "title": title,
                                            "description": description, "approval_token": approval_token})


def make_tools_client(settings: Settings, identity_token: str, request_id: Optional[str] = None,
                      service: Optional[MaintenanceService] = None) -> ToolsClient:
    """Transport : local (appel direct, tests) | stdio (sous-processus MCP) | http (service MCP séparé)."""
    if settings.mcp_transport == "local" or service is not None:
        service = service or MaintenanceService(settings.mcp_db_path, identity_secret(settings), approval_secret(settings))
        return LocalToolsClient(service, identity_token, request_id)
    if settings.mcp_transport == "http":
        return McpHttpClient(settings, identity_token, request_id)
    return McpStdioClient(settings, identity_token, request_id)
