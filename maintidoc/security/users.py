"""Authentification et autorisation RBAC (Étape 5).

  Authentification : identifiant + mot de passe (empreinte PBKDF2-SHA256, comparaison à temps constant),
                     verrouillage après N échecs, comptes de démo interdits en production -> JWT signé.
  Révocation       : déconnexion = jti du JWT ajouté à une liste de révocation (SQLite partagée).
  Autorisation     : RBAC — rôle -> permissions (config/rbac.yaml) ; groupes -> documents (document_acl.yaml).
Les noms DEMO_USERS / ROLE_PERMISSIONS / demo_token / authenticate / can des étapes 0-4 sont conservés.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

import yaml

from ..config import ROOT, Settings
from .secrets import is_production
from .tokens import TokenError, get_secret, issue_identity, verify_identity


def _load_yaml(env: str, default: Path) -> dict:
    path = Path(os.environ.get(env, str(default)))
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


_USERS_CFG = _load_yaml("MAINTIDOC_USERS_FILE", ROOT / "config" / "users.yaml")
_RBAC_CFG = _load_yaml("MAINTIDOC_RBAC_FILE", ROOT / "config" / "rbac.yaml")

DEMO_USERS: dict[str, dict] = {
    uid: {"role": u["role"], "groups": list(u["groups"]), "name": u.get("name", uid)}
    for uid, u in (_USERS_CFG.get("users") or {}).items()
}
ROLE_PERMISSIONS: dict[str, set[str]] = {
    role: set(r.get("permissions", [])) for role, r in (_RBAC_CFG.get("roles") or {}).items()
}
ALL_PERMISSIONS: dict[str, str] = dict(_RBAC_CFG.get("permissions") or {})


class AuthError(PermissionError):
    pass


def identity_secret(settings: Settings) -> str:
    return settings.identity_secret or get_secret("MAINTIDOC_IDENTITY_SECRET")


def approval_secret(settings: Settings) -> str:
    return settings.approval_secret or get_secret("MAINTIDOC_APPROVAL_SECRET")


def _previous(settings: Settings) -> list[str]:
    return [s for s in (settings.identity_secret_previous or "").split(",") if s]


# --------------------------------------------------------------------------- #
# Mots de passe
# --------------------------------------------------------------------------- #
def hash_password(password: str, iterations: int = 240_000) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_b64, digest_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(iterations))
    return hmac.compare_digest(digest, base64.b64decode(digest_b64))


class _Failures:
    """Compteur d'échecs de connexion (anti force brute) : verrouillage 15 min après N échecs."""

    def __init__(self) -> None:
        self._data: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def record(self, user: str) -> None:
        with self._lock:
            self._data.setdefault(user, []).append(time.time())

    def locked(self, user: str, max_failures: int, window_s: int = 900) -> bool:
        with self._lock:
            recent = [t for t in self._data.get(user, []) if time.time() - t < window_s]
            self._data[user] = recent
            return len(recent) >= max_failures

    def reset(self, user: str) -> None:
        with self._lock:
            self._data.pop(user, None)


FAILURES = _Failures()


def login(settings: Settings, username: str, password: str) -> str:
    """Vérifie identifiant + mot de passe et renvoie un JWT. Message d'erreur identique dans tous les cas
    (on ne révèle pas si l'identifiant existe)."""
    generic = AuthError("Identifiant ou mot de passe incorrect")
    if FAILURES.locked(username, settings.login_max_failures):
        raise AuthError("Compte temporairement verrouillé après plusieurs échecs")
    u = (_USERS_CFG.get("users") or {}).get(username)
    if u is None or not verify_password(password, u.get("password_hash", "")):
        FAILURES.record(username)
        raise generic
    if u.get("demo") and is_production():
        raise AuthError("Compte de démonstration désactivé en production")
    FAILURES.reset(username)
    return issue_identity(username, u["role"], _groups(username, u), identity_secret(settings), settings.jwt_ttl_s)


def _groups(user_id: str, u: dict) -> list[str]:
    """Groupes du profil + groupe personnel : donne accès aux PDF que l'utilisateur a lui-même importés."""
    from ..ingestion.uploads import personal_group

    return list(u["groups"]) + [personal_group(user_id)]


def link_codes(settings: Settings):
    """Codes de liaison WhatsApp (SQLite partagée : l'application web et l'API peuvent être deux processus)."""
    from .link_codes import LinkCodes

    path = settings.checkpoint_db_path.parent / "link_codes.sqlite"
    if str(path) not in _LINK_CODES:
        _LINK_CODES[str(path)] = LinkCodes(path)
    return _LINK_CODES[str(path)]


_LINK_CODES: dict = {}


def login_with_code(settings: Settings, code: str) -> str:
    """Échange un code de liaison contre un JWT normal : mêmes rôle, groupes et durée qu'une connexion par mot de passe."""
    user_id = link_codes(settings).redeem(code)
    u = (_USERS_CFG.get("users") or {}).get(user_id) if user_id else None
    if u is None:
        raise AuthError("Code de liaison invalide ou expiré")
    if u.get("demo") and is_production():
        raise AuthError("Compte de démonstration désactivé en production")
    return issue_identity(user_id, u["role"], _groups(user_id, u), identity_secret(settings), settings.jwt_ttl_s)


def demo_token(settings: Settings, user_id: str) -> str:
    """Jeton direct pour un utilisateur de démo (tests, notebook, CLI). Interdit en production."""
    if is_production():
        raise AuthError("Jetons de démonstration interdits en production")
    u = DEMO_USERS[user_id]
    return issue_identity(user_id, u["role"], _groups(user_id, u), identity_secret(settings), settings.jwt_ttl_s)


# --------------------------------------------------------------------------- #
# Révocation (déconnexion)
# --------------------------------------------------------------------------- #
class RevocationList:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.execute("CREATE TABLE IF NOT EXISTS revoked (jti TEXT PRIMARY KEY, exp INTEGER)")
        self._lock = threading.Lock()

    def revoke(self, jti: str, exp: int) -> None:
        with self._lock:
            self.conn.execute("INSERT OR IGNORE INTO revoked VALUES (?, ?)", (jti, exp))
            self.conn.execute("DELETE FROM revoked WHERE exp < ?", (int(time.time()),))  # purge

    def is_revoked(self, jti: str) -> bool:
        with self._lock:
            return self.conn.execute("SELECT 1 FROM revoked WHERE jti = ?", (jti,)).fetchone() is not None


_REVOCATIONS: dict[str, RevocationList] = {}


def revocations(settings: Settings) -> RevocationList:
    path = settings.checkpoint_db_path.parent / "revoked.sqlite"
    key = str(path)
    if key not in _REVOCATIONS:
        _REVOCATIONS[key] = RevocationList(path)
    return _REVOCATIONS[key]


def authenticate(settings: Settings, token: str) -> dict:
    user = verify_identity(token, identity_secret(settings), _previous(settings))
    if revocations(settings).is_revoked(user["jti"]):
        raise TokenError("jeton révoqué (déconnexion)")
    if user["role"] not in ROLE_PERMISSIONS:
        raise TokenError("rôle inconnu")
    return user


def logout(settings: Settings, token: str) -> None:
    user = authenticate(settings, token)
    revocations(settings).revoke(user["jti"], int(user["exp"]))


# --------------------------------------------------------------------------- #
# Autorisation
# --------------------------------------------------------------------------- #
def can(user: dict, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get((user or {}).get("role", ""), set())


def permissions_of(user: dict) -> list[str]:
    return sorted(ROLE_PERMISSIONS.get((user or {}).get("role", ""), set()))


def require(user: dict, permission: str) -> None:
    if not can(user, permission):
        raise AuthError(f"Permission « {permission} » refusée au rôle « {(user or {}).get('role')} »")


def user_profile(user_id: str) -> Optional[dict]:
    u = DEMO_USERS.get(user_id)
    return {"user_id": user_id, **u} if u else None
