"""API FastAPI — backend de la figure d'architecture « Backend — FastAPI + LangGraph » (Étapes 5 et 7).

Lancement :
    uvicorn maintidoc.api.main:app --port 8000        puis http://localhost:8000/docs
Toute la logique (JWT, RBAC, quotas, audit, métriques, ACL documentaire) est dans api/backend.py.

Authentification : POST /auth/login (identifiant + mot de passe) -> JWT ; en-tête  Authorization: Bearer <JWT>.
Endpoints :
    GET  /health                                  état (public, sans détail sensible)
    POST /auth/login | /auth/logout | GET /auth/me
    POST /auth/link-code | POST /auth/link        code à usage unique -> relier un numéro WhatsApp au compte
    POST /auth/demo-token                         développement uniquement (désactivé en production)
    POST /ask                                     question + photo -> réponse sourcée (AgentResponse)
    POST /threads/{thread_id}/decision            validation humaine : approve | edit | reject
    GET  /documents/{document_id}/pages/{page}    contenu d'une page citée (filtré par groupe)
    GET  /elements/{element_id}/image             figure citée (contrôle d'accès à l'ouverture)
    GET  /audit                                   journal d'audit (view_audit)
    POST /documents/upload                        importer un PDF personnel (upload_documents ; visible par son auteur)
    GET  /documents/mine | DELETE /documents/mine/{document_id}   PDF importés par l'utilisateur
    GET  /demo/inventory | POST /demo/search | GET /demo/mcp/{outil} | GET /demo/mcp-journal
    POST /demo/securite | GET /demo/plateforme    démonstration des étiquettes État actuel → 7 (mêmes contrôles)
    POST /admin/ingest                            indexation (ingest_documents)
    GET  /metrics                                 métriques Prometheus (view_metrics ou jeton de collecte)
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel

from ..config import get_settings
from ..schemas import AgentResponse
from ..security.secrets import is_production
from ..security.users import DEMO_USERS, demo_token
from .backend import ApiError, Backend

settings = get_settings()
app = FastAPI(title="MaintiDoc API", version=settings.app_version,
              description="Assistant documentaire multimodal et agentique pour la maintenance (SAN, switches FC)",
              docs_url=None if is_production() else "/docs")


@lru_cache(maxsize=1)
def backend() -> Backend:
    settings.ensure_dirs()
    return Backend(settings)


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse({"detail": exc.message}, status_code=exc.status)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


def bearer(authorization: Optional[str] = Header(default=None)) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "En-tête Authorization: Bearer <jeton> requis")
    return authorization.split(" ", 1)[1].strip()


class LoginRequest(BaseModel):
    username: str
    password: str


class LinkRequest(BaseModel):
    code: str
    channel: Literal["whatsapp", "telegram", "discord"] = "whatsapp"


class DemoTokenRequest(BaseModel):
    user_id: Literal["tech.amine", "tech.nadia", "resp.sara", "invite.yanis", "admin.lina"]


class Decision(BaseModel):
    action: Literal["approve", "edit", "reject"]
    content_hash: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None


@app.get("/health")
def health() -> dict:
    h = backend().health()
    return {k: h[k] for k in ("status", "version", "llm_available", "mcp_transport")} if is_production() else h


@app.post("/auth/login")
def login(req: LoginRequest) -> dict:
    return backend().login(req.username, req.password)


@app.post("/auth/link-code")
def link_code(token: str = Depends(bearer)) -> dict:
    return backend().create_link_code(token)


@app.post("/auth/link")
def link(req: LinkRequest) -> dict:
    return backend().login_with_code(req.code, req.channel)


@app.post("/auth/logout", status_code=204)
def logout(token: str = Depends(bearer)) -> None:
    backend().logout(token)


@app.get("/auth/me")
def me(token: str = Depends(bearer)) -> dict:
    return backend().me(token)


@app.post("/auth/demo-token")
def auth_demo(req: DemoTokenRequest) -> dict:
    if is_production():
        raise HTTPException(404, "Indisponible")
    return {"access_token": demo_token(settings, req.user_id), "token_type": "bearer",
            "user": {"user_id": req.user_id, **DEMO_USERS[req.user_id]}}


@app.post("/ask", response_model=AgentResponse)
async def ask(question: str = Form(...), photo: Optional[UploadFile] = File(default=None),
              thread_id: Optional[str] = Form(default=None), visual_query: str = Form(default=""),
              token: str = Depends(bearer)) -> AgentResponse:
    data = None
    if photo is not None:
        data = await photo.read(settings.max_image_bytes + 1)
        if len(data) > settings.max_image_bytes:
            raise HTTPException(413, "Image trop volumineuse")
    return backend().ask(token, question, data or None, thread_id, visual_query[:200])


@app.post("/threads/{thread_id}/decision", response_model=AgentResponse)
def decision(thread_id: str, body: Decision, token: str = Depends(bearer)) -> AgentResponse:
    return backend().decide(token, thread_id, body.action, body.content_hash, body.title, body.description)


@app.get("/documents/{document_id}/pages/{page}")
def page(document_id: str, page: int, token: str = Depends(bearer)) -> list[dict]:
    return backend().page(token, document_id, page)


@app.get("/elements/{element_id}/image")
def element_image(element_id: str, token: str = Depends(bearer)) -> Response:
    return Response(backend().figure_bytes(token, element_id), media_type="image/png")


@app.get("/audit")
def audit(limit: int = 200, event: Optional[str] = None, token: str = Depends(bearer)) -> list[dict]:
    return backend().audit_entries(token, min(limit, 1000), event)


@app.post("/documents/upload")
async def upload_document(file: UploadFile = File(...), token: str = Depends(bearer)) -> dict:
    from ..ingestion.uploads import MAX_UPLOAD_MB

    limit = MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"PDF trop volumineux (maximum {MAX_UPLOAD_MB} Mo)")
    return backend().upload_document(token, file.filename or "document.pdf", data)


@app.get("/documents/mine")
def my_documents(token: str = Depends(bearer)) -> list[dict]:
    return backend().my_documents(token)


@app.delete("/documents/mine/{document_id}")
def remove_document(document_id: str, token: str = Depends(bearer)) -> dict:
    return {"removed": backend().remove_document(token, document_id)}


@app.get("/demo/inventory")
def demo_inventory(token: str = Depends(bearer)) -> dict:
    return backend().demo_inventory(token)


@app.post("/demo/search")
async def demo_search(query: str = Form(...), flags: str = Form(default="{}"),
                      photo: Optional[UploadFile] = File(default=None), token: str = Depends(bearer)) -> dict:
    import json

    data = None
    if photo is not None:
        data = await photo.read(settings.max_image_bytes + 1)
        if len(data) > settings.max_image_bytes:
            raise HTTPException(413, "Image trop volumineuse")
    try:
        parsed = {k: bool(v) for k, v in json.loads(flags or "{}").items()}
    except (ValueError, AttributeError):
        raise HTTPException(400, "flags : objet JSON attendu") from None
    return backend().demo_search(token, query, data or None, parsed)


@app.get("/demo/mcp/{tool}")
def demo_mcp(tool: str, equipment_id: str, token: str = Depends(bearer)) -> dict:
    return backend().demo_mcp(token, tool, equipment_id)


@app.get("/demo/mcp-journal")
def demo_mcp_journal(token: str = Depends(bearer)) -> dict:
    return backend().demo_mcp_journal(token)


@app.post("/demo/securite")
def demo_securite(texte: str = Form(default=""), token: str = Depends(bearer)) -> dict:
    return backend().demo_securite(token, texte)


@app.get("/demo/plateforme")
def demo_plateforme(token: str = Depends(bearer)) -> dict:
    return backend().demo_plateforme(token)


@app.post("/admin/ingest")
def ingest(force: bool = False, token: str = Depends(bearer)) -> dict:
    return backend().ingest(token, force)


@app.get("/metrics", response_class=PlainTextResponse)
def metrics(authorization: Optional[str] = Header(default=None),
            x_metrics_token: Optional[str] = Header(default=None)) -> str:
    token = authorization.split(" ", 1)[1] if authorization and " " in authorization else None
    return backend().metrics_text(token, x_metrics_token)
