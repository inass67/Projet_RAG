"""Jetons signés : identité (JWT standard, Étape 5) et approbation humaine d'un ticket (Étape 4).

Étape 4 utilisait un format HMAC maison. Étape 5 : JWT (RFC 7519) via PyJWT, algorithme HS256, avec :
  - iss / aud      : le jeton n'est accepté que par MaintiDoc (pas réutilisable ailleurs) ;
  - iat / nbf / exp: durée de vie courte (1 h par défaut) ;
  - jti            : identifiant unique -> révocation possible (déconnexion) ;
  - typ            : un jeton d'approbation ne peut pas servir d'identité, et inversement ;
  - kid            : identifiant de clé -> ROTATION des secrets (l'ancienne clé reste acceptée en vérification).

  Jeton d'IDENTITÉ   : qui est l'utilisateur (sub, role, groups) -> vérifié par l'API ET par le serveur MCP.
  Jeton d'APPROBATION: « l'utilisateur U a approuvé EXACTEMENT ce contenu (empreinte H) » :
                       lié à l'utilisateur, au contenu, à durée limitée, à usage unique (approval_id).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from typing import Any, Iterable, Optional

import jwt

from .secrets import read_secret

ALGORITHM = "HS256"


class TokenError(ValueError):
    pass


def get_secret(env_name: str) -> str:
    """Compatibilité étapes 0-4 : lit un secret (fichier Docker, env, ou secret temporaire en dev)."""
    return read_secret(env_name)


def _issuer() -> str:
    return os.environ.get("MAINTIDOC_JWT_ISSUER", "maintidoc-api")


def _audience() -> str:
    return os.environ.get("MAINTIDOC_JWT_AUDIENCE", "maintidoc")


def key_id(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def _encode(claims: dict[str, Any], secret: str) -> str:
    return jwt.encode(claims, secret, algorithm=ALGORITHM, headers={"kid": key_id(secret)})


def _decode(token: str, secrets: Iterable[str], typ: str) -> dict[str, Any]:
    keys = {key_id(s): s for s in secrets if s}
    try:
        header = jwt.get_unverified_header(token)
    except (jwt.PyJWTError, AttributeError, TypeError):
        raise TokenError("jeton mal formé") from None
    secret = keys.get(header.get("kid", ""))
    if secret is None:
        raise TokenError("signature invalide (clé inconnue)")
    try:
        claims = jwt.decode(token, secret, algorithms=[ALGORITHM], audience=_audience(), issuer=_issuer(),
                            options={"require": ["exp", "iat", "sub", "jti", "typ"]})
    except jwt.ExpiredSignatureError:
        raise TokenError("jeton expiré") from None
    except jwt.InvalidSignatureError:
        raise TokenError("signature invalide") from None
    except jwt.PyJWTError as exc:
        raise TokenError(f"jeton invalide ({exc.__class__.__name__})") from None
    if claims.get("typ") != typ:
        raise TokenError(f"type de jeton inattendu (attendu : {typ})")
    return claims


def _previous_secrets() -> list[str]:
    return [s for s in os.environ.get("MAINTIDOC_IDENTITY_SECRET_PREVIOUS", "").split(",") if s]


# --------------------------------------------------------------------------- #
# Identité
# --------------------------------------------------------------------------- #
def issue_identity(user_id: str, role: str, groups: list[str], secret: str, ttl_s: int = 3600) -> str:
    now = int(time.time())
    return _encode({"typ": "identity", "iss": _issuer(), "aud": _audience(), "sub": user_id, "role": role,
                    "groups": sorted(groups), "iat": now, "nbf": now - 5, "exp": now + ttl_s,
                    "jti": uuid.uuid4().hex}, secret)


def verify_identity(token: str, secret: str, previous: Optional[list[str]] = None) -> dict[str, Any]:
    c = _decode(token, [secret, *(previous if previous is not None else _previous_secrets())], "identity")
    return {"user_id": c["sub"], "role": c["role"], "groups": list(c["groups"]), "jti": c["jti"], "exp": c["exp"]}


# --------------------------------------------------------------------------- #
# Approbation humaine
# --------------------------------------------------------------------------- #
def ticket_content_hash(equipment_id: str, title: str, description: str) -> str:
    """Empreinte du contenu EXACT du ticket : la moindre modification change l'empreinte."""
    canonical = json.dumps({"equipment_id": equipment_id.strip(), "title": title.strip(),
                            "description": description.strip()}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def issue_approval(approver_id: str, content_hash: str, secret: str, ttl_s: int = 900,
                   thread_id: Optional[str] = None) -> str:
    now = int(time.time())
    return _encode({"typ": "approval", "iss": _issuer(), "aud": _audience(), "approval_id": str(uuid.uuid4()),
                    "sub": approver_id, "content_hash": content_hash, "thread_id": thread_id,
                    "iat": now, "exp": now + ttl_s, "jti": uuid.uuid4().hex}, secret)


def verify_approval(token: str, secret: str, approver_id: str, content_hash: str) -> dict[str, Any]:
    c = _decode(token, [secret], "approval")
    if c["sub"] != approver_id:
        raise TokenError("approbation émise pour un autre utilisateur")
    if c["content_hash"] != content_hash:
        raise TokenError("le contenu du ticket a changé depuis l'approbation : nouvelle validation requise")
    return c
