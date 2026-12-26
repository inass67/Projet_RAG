"""Gestion des secrets (Étape 5) — sujet §9 : « secrets injectés à l'exécution, exclus de Git, des prompts et des journaux ».

Ordre de lecture d'un secret NOM :
  1. fichier désigné par NOM_FILE         (Docker secrets : /run/secrets/...)  — recommandé en production ;
  2. variable d'environnement NOM          (ou fichier .env, jamais commité) ;
  3. développement uniquement : secret aléatoire temporaire (avertissement) ; en production : ERREUR au démarrage.
Les secrets ne sont jamais écrits dans le code, les prompts, l'état du graphe ni les journaux (voir audit.redact).
"""
from __future__ import annotations

import os
import secrets as _secrets
import warnings
from pathlib import Path

REQUIRED = ("MAINTIDOC_IDENTITY_SECRET", "MAINTIDOC_APPROVAL_SECRET")
MIN_LENGTH = 32
WEAK_VALUES = {"", "changeme", "secret", "maintidoc", "password", "test"}


class SecretError(RuntimeError):
    pass


def is_production() -> bool:
    return os.environ.get("MAINTIDOC_ENV", "development").lower() == "production"


def read_secret(name: str, required: bool = True) -> str:
    file_var = os.environ.get(f"{name}_FILE")
    if file_var:
        path = Path(file_var)
        if not path.exists():
            raise SecretError(f"{name}_FILE pointe vers un fichier absent")
        value = path.read_text(encoding="utf-8").strip()
        os.environ[name] = value  # les sous-processus (serveur MCP stdio) en héritent
        return value
    value = os.environ.get(name, "")
    if value:
        return value
    if not required:
        return ""
    if is_production():
        raise SecretError(f"Secret {name} manquant : refus de démarrer en production")
    value = _secrets.token_urlsafe(32)
    os.environ[name] = value
    warnings.warn(f"{name} absent : secret temporaire généré pour cette session (définissez-le dans .env).")
    return value


def check_secrets() -> list[str]:
    """Contrôle au démarrage. Production : lève une erreur ; développement : renvoie des avertissements."""
    problems = []
    for name in REQUIRED:
        value = os.environ.get(name, "")
        if not value and os.environ.get(f"{name}_FILE"):
            continue
        if value.lower() in WEAK_VALUES:
            problems.append(f"{name} absent ou trivial")
        elif len(value) < MIN_LENGTH:
            problems.append(f"{name} trop court (< {MIN_LENGTH} caractères)")
    if os.environ.get("MAINTIDOC_IDENTITY_SECRET") and \
            os.environ.get("MAINTIDOC_IDENTITY_SECRET") == os.environ.get("MAINTIDOC_APPROVAL_SECRET"):
        problems.append("les secrets d'identité et d'approbation doivent être différents")
    if problems and is_production():
        raise SecretError("Configuration des secrets refusée en production : " + "; ".join(problems))
    return problems


def secret_values() -> list[str]:
    """Valeurs actuellement chargées (pour les masquer dans les journaux)."""
    names = [*REQUIRED, "MAINTIDOC_IDENTITY_SECRET_PREVIOUS", "POSTGRES_PASSWORD", "TELEGRAM_BOT_TOKEN",
             "DISCORD_BOT_TOKEN", "WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", "GRAFANA_ADMIN_PASSWORD"]
    return [os.environ[n] for n in names if len(os.environ.get(n, "")) >= 8]
