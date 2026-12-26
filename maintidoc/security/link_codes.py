"""Codes de liaison à usage unique : relier un numéro WhatsApp à un compte MaintiDoc sans envoyer de mot de passe.

WhatsApp ne permet pas d'effacer un message reçu : un « /login identifiant mot_de_passe » resterait donc lisible dans la
conversation. L'utilisateur, déjà connecté dans l'application web, demande un code ; il l'envoie depuis son téléphone.
Le code est aléatoire (40 bits), valable 5 minutes, utilisable une seule fois, et seule son EMPREINTE est enregistrée.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sans I, O, 0, 1 (confusions à la lecture)
TTL_S = 300
MAX_ACTIVE = 4   # codes valables en même temps pour un même compte


def normalize_code(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _digest(code: str) -> str:
    return hashlib.sha256(normalize_code(code).encode()).hexdigest()


class LinkCodes:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.execute("CREATE TABLE IF NOT EXISTS link_codes (digest TEXT PRIMARY KEY, user_id TEXT, exp REAL)")
        self._lock = threading.Lock()

    def create(self, user_id: str) -> str:
        code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        with self._lock:
            # Quelques codes valables à la fois : l'onglet d'appel en demande un tout seul, il ne doit pas annuler
            # celui que la personne est en train d'envoyer depuis son téléphone. Les codes expirés sont purgés.
            self.conn.execute("DELETE FROM link_codes WHERE exp < ? OR (user_id = ? AND digest NOT IN (SELECT digest FROM "
                              "link_codes WHERE user_id = ? ORDER BY exp DESC LIMIT ?))",
                              (time.time(), user_id, user_id, MAX_ACTIVE - 1))
            self.conn.execute("INSERT INTO link_codes VALUES (?, ?, ?)", (_digest(code), user_id, time.time() + TTL_S))
        return f"{code[:4]}-{code[4:]}"

    def redeem(self, code: str) -> Optional[str]:
        """Renvoie l'utilisateur et DÉTRUIT le code (une seule instruction SQL : pas de double utilisation)."""
        with self._lock:
            row = self.conn.execute("DELETE FROM link_codes WHERE digest = ? AND exp >= ? RETURNING user_id",
                                    (_digest(code), time.time())).fetchone()
        return row[0] if row else None
