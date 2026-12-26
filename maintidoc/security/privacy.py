"""Données personnelles (Étape 5) — sujet §9 : « minimisation, anonymisation, chiffrement et durée de conservation ».

  - scrub_pii()      : masque e-mails et numéros de téléphone (ingestion, journaux) ;
  - pseudonym()      : identifiant stable non réversible (HMAC) pour les statistiques sans nom ;
  - Chiffrement      : au repos, assuré par les volumes chiffrés de l'hébergeur / PostgreSQL (TDE) — hors code ;
                       en transit, TLS terminé par le reverse proxy (voir docs/SECURITE.md).
  - Conservation     : purge des journaux après MAINTIDOC_LOG_RETENTION_DAYS (audit.purge_old).
"""
from __future__ import annotations

import hashlib
import hmac
import re

EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
# Numéros nationaux (0X XX XX XX XX) ou internationaux (+212 6 XX XX XX XX) ; ne touche pas aux dates ni aux codes.
PHONE_RE = re.compile(r"(?:(?<![\w+])\+\d{2,3}[\s.-]?\d|(?<![\w-])0\d)(?:[\s.-]?\d{2}){4}(?![\w-])")


def scrub_pii(text: str) -> tuple[str, int]:
    if not text:
        return text, 0
    n = 0
    text, k = EMAIL_RE.subn("[e-mail masqué]", text)
    n += k
    text, k = PHONE_RE.subn("[téléphone masqué]", text)
    return text, n + k


def pseudonym(value: str, key: str) -> str:
    return hmac.new(key.encode(), value.encode(), hashlib.sha256).hexdigest()[:12]
