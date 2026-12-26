"""Service de maintenance de DÉMONSTRATION (logique métier du serveur MCP).

Base SQLite (data/mcp/maintenance.sqlite) :
  equipment     : équipements et groupes autorisés
  interventions : historique (initialisé depuis la section 6 du manuel : INC-104 à INC-130)
  tickets       : tickets créés via MaintiDoc (uniquement après approbation humaine)
  used_approvals: jetons d'approbation déjà consommés
  audit_log     : traçabilité de CHAQUE appel d'outil (qui, quoi, quand, résultat) — sans contenu brut

Règles appliquées côté serveur À CHAQUE APPEL (on ne fait pas confiance au client) :
  1. identité valide (jeton signé) ;
  2. rôle autorisé pour l'outil ;
  3. l'utilisateur partage un groupe avec l'équipement ;
  4. create_ticket : jeton d'approbation valide, émis pour CET utilisateur et pour CE contenu exact ;
  5. idempotence : la clé = empreinte de l'approbation ; un second appel renvoie le même ticket, sans doublon.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..security.tokens import TokenError, ticket_content_hash, verify_approval, verify_identity
from ..security.users import ROLE_PERMISSIONS

OPEN_STATUSES = ("ouvert", "en_suivi")

# Historique fictif repris du manuel SAN-MAN-001, section 6 (page 7).
# Hypothèse documentée : la colonne « Observation / suite » indique un suivi en cours -> statut « en_suivi ».
SEED_INTERVENTIONS = [
    ("INC-104", "2026-09-18", "Fabric A", "Perte temporaire de chemin HBA1 ; surveillance"),
    ("INC-117", "2026-10-02", "Disque B03", "Pre-alerte ; examen du groupe de protection"),
    ("INC-125", "2026-10-20", "Volume VOL-DB", "Capacite a 88 % ; analyse de tendance"),
    ("INC-130", "2026-10-25", "Controleur B", "Evenement non reproductible ; suivi"),
]

# Étape 5 : 2e famille d'équipements (corpus synthétique SWF-MAN-002), visible du seul groupe « reseau ».
SEED_EQUIPMENT = [
    ("SAN-LAB-2000", "Baie SAN-LAB 2000 (fictive)", "SAN", ["maintenance"]),
    ("SW-FC-200-A", "Switch FC SW-FC 200, fabric A (fictif)", "SWITCH-FC", ["reseau"]),
    ("SW-FC-200-B", "Switch FC SW-FC 200, fabric B (fictif)", "SWITCH-FC", ["reseau"]),
]
SEED_SWITCH_INTERVENTIONS = [
    ("INC-201", "SW-FC-200-A", "2026-10-05", "SW-FC-200-A FAN2", "Bruit anormal du ventilateur ; surveillance"),
    ("INC-214", "SW-FC-200-A", "2026-11-02", "SW-FC-200-A chassis", "TMP-01 recurrent l'apres-midi ; suivi"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS equipment (
    equipment_id TEXT PRIMARY KEY, name TEXT, equipment_type TEXT, access_groups TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS interventions (
    ticket_id TEXT PRIMARY KEY, equipment_id TEXT NOT NULL, date TEXT, asset TEXT, observation TEXT,
    status TEXT NOT NULL, source TEXT);
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY, equipment_id TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL,
    status TEXT NOT NULL, created_by TEXT NOT NULL, approved_by TEXT NOT NULL, approval_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE, content_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS used_approvals (approval_id TEXT PRIMARY KEY, used_at TEXT, ticket_id TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, request_id TEXT, user_id TEXT, role TEXT,
    tool TEXT NOT NULL, equipment_id TEXT, outcome TEXT NOT NULL, detail TEXT, args_hash TEXT);
"""

TOOL_PERMISSION = {
    "get_equipment_history": "read_history",
    "get_open_tickets": "read_tickets",
    "create_ticket": "create_ticket",
}


class ToolError(RuntimeError):
    """Erreur renvoyée proprement à l'appelant (refus, paramètre invalide...)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class MaintenanceService:
    def __init__(self, db_path: Path, identity_secret: str, approval_secret: str) -> None:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.identity_secret = identity_secret
        self.approval_secret = approval_secret
        self._seed()

    def _seed(self) -> None:
        for eq_id, name, kind, groups in SEED_EQUIPMENT:
            self.conn.execute("INSERT OR IGNORE INTO equipment VALUES (?,?,?,?)", (eq_id, name, kind, json.dumps(groups)))
        for tid, date, asset, obs in SEED_INTERVENTIONS:
            self.conn.execute("INSERT OR IGNORE INTO interventions VALUES (?,?,?,?,?,?,?)",
                              (tid, "SAN-LAB-2000", date, asset, obs, "en_suivi", "SAN-MAN-001 p.7"))
        for tid, eq_id, date, asset, obs in SEED_SWITCH_INTERVENTIONS:
            self.conn.execute("INSERT OR IGNORE INTO interventions VALUES (?,?,?,?,?,?,?)",
                              (tid, eq_id, date, asset, obs, "en_suivi", "SWF-MAN-002 p.4"))

    # ------------------------------------------------------------------ #
    def _audit(self, user: Optional[dict], tool: str, equipment_id: Optional[str], outcome: str,
               detail: str = "", args: Optional[dict] = None, request_id: Optional[str] = None) -> None:
        args_hash = hashlib.sha256(json.dumps(args or {}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
        self.conn.execute(
            "INSERT INTO audit_log (ts, request_id, user_id, role, tool, equipment_id, outcome, detail, args_hash) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (_now(), request_id, (user or {}).get("user_id"), (user or {}).get("role"), tool, equipment_id,
             outcome, detail[:200], args_hash))

    def _authorize(self, identity_token: str, tool: str, equipment_id: str, args: dict,
                   request_id: Optional[str]) -> dict:
        try:
            user = verify_identity(identity_token, self.identity_secret)
        except TokenError as exc:
            self._audit(None, tool, equipment_id, "refusé", f"identité invalide : {exc}", args, request_id)
            raise ToolError(f"Accès refusé : identité invalide ({exc})") from None
        if TOOL_PERMISSION[tool] not in ROLE_PERMISSIONS.get(user["role"], set()):
            self._audit(user, tool, equipment_id, "refusé", "rôle non autorisé", args, request_id)
            raise ToolError(f"Accès refusé : le rôle « {user['role']} » ne peut pas utiliser {tool}")
        row = self.conn.execute("SELECT access_groups FROM equipment WHERE equipment_id = ?", (equipment_id,)).fetchone()
        if row is None:
            self._audit(user, tool, equipment_id, "erreur", "équipement inconnu", args, request_id)
            raise ToolError(f"Équipement inconnu : {equipment_id}")
        if not set(json.loads(row["access_groups"])) & set(user["groups"]):
            self._audit(user, tool, equipment_id, "refusé", "groupe non autorisé", args, request_id)
            raise ToolError("Accès refusé : vous n'avez pas accès à cet équipement")
        return user

    # ------------------------------------------------------------------ #
    # Outils exposés par le serveur MCP
    # ------------------------------------------------------------------ #
    def get_equipment_history(self, identity_token: str, equipment_id: str, request_id: Optional[str] = None) -> dict:
        user = self._authorize(identity_token, "get_equipment_history", equipment_id, {"equipment_id": equipment_id}, request_id)
        rows = self.conn.execute("SELECT ticket_id, date, asset, observation, status, source FROM interventions "
                                 "WHERE equipment_id = ? ORDER BY date DESC", (equipment_id,)).fetchall()
        created = self.conn.execute("SELECT ticket_id, created_at AS date, title AS observation, status FROM tickets "
                                    "WHERE equipment_id = ? ORDER BY created_at DESC", (equipment_id,)).fetchall()
        items = [dict(r) for r in rows] + [{**dict(r), "asset": None, "source": "MaintiDoc"} for r in created]
        self._audit(user, "get_equipment_history", equipment_id, "ok", f"{len(items)} éléments", None, request_id)
        return {"equipment_id": equipment_id, "count": len(items), "interventions": items}

    def get_open_tickets(self, identity_token: str, equipment_id: str, request_id: Optional[str] = None) -> dict:
        user = self._authorize(identity_token, "get_open_tickets", equipment_id, {"equipment_id": equipment_id}, request_id)
        marks = ",".join("?" * len(OPEN_STATUSES))
        hist = self.conn.execute(f"SELECT ticket_id, date, asset, observation AS title, status FROM interventions "
                                 f"WHERE equipment_id = ? AND status IN ({marks})", (equipment_id, *OPEN_STATUSES)).fetchall()
        new = self.conn.execute(f"SELECT ticket_id, created_at AS date, NULL AS asset, title, status FROM tickets "
                                f"WHERE equipment_id = ? AND status IN ({marks})", (equipment_id, *OPEN_STATUSES)).fetchall()
        items = [dict(r) for r in hist] + [dict(r) for r in new]
        self._audit(user, "get_open_tickets", equipment_id, "ok", f"{len(items)} tickets ouverts", None, request_id)
        return {"equipment_id": equipment_id, "count": len(items), "tickets": items}

    def create_ticket(self, identity_token: str, equipment_id: str, title: str, description: str,
                      approval_token: str, request_id: Optional[str] = None) -> dict:
        args = {"equipment_id": equipment_id, "title": title, "description": description}
        user = self._authorize(identity_token, "create_ticket", equipment_id, args, request_id)
        if not title.strip() or not description.strip() or len(title) > 200 or len(description) > 4000:
            self._audit(user, "create_ticket", equipment_id, "refusé", "contenu invalide", args, request_id)
            raise ToolError("Titre ou description vide ou trop long")

        # 1. Validation humaine OBLIGATOIRE : jeton lié à l'utilisateur ET au contenu exact.
        content_hash = ticket_content_hash(equipment_id, title, description)
        try:
            approval = verify_approval(approval_token, self.approval_secret, user["user_id"], content_hash)
        except TokenError as exc:
            self._audit(user, "create_ticket", equipment_id, "refusé", f"approbation invalide : {exc}", args, request_id)
            raise ToolError(f"Création refusée : approbation humaine invalide ({exc})") from None

        # 2. Idempotence : même approbation -> même ticket (aucun doublon, même si l'appel est rejoué).
        idem_key = hashlib.sha256(approval["approval_id"].encode()).hexdigest()
        existing = self.conn.execute("SELECT * FROM tickets WHERE idempotency_key = ?", (idem_key,)).fetchone()
        if existing is not None:
            self._audit(user, "create_ticket", equipment_id, "doublon évité", existing["ticket_id"], args, request_id)
            return {**dict(existing), "duplicate": True}

        # 3. Création atomique.
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            ticket_id = self._next_ticket_id()
            now = _now()
            self.conn.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              (ticket_id, equipment_id, title.strip(), description.strip(), "ouvert",
                               user["user_id"], approval["sub"], approval["approval_id"], idem_key, content_hash, now))
            self.conn.execute("INSERT INTO used_approvals VALUES (?,?,?)", (approval["approval_id"], now, ticket_id))
            self.conn.execute("COMMIT")
        except sqlite3.IntegrityError:
            self.conn.execute("ROLLBACK")
            existing = self.conn.execute("SELECT * FROM tickets WHERE idempotency_key = ?", (idem_key,)).fetchone()
            return {**dict(existing), "duplicate": True}
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        self._audit(user, "create_ticket", equipment_id, "créé", ticket_id, args, request_id)
        row = self.conn.execute("SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)).fetchone()
        return {**dict(row), "duplicate": False}

    # ------------------------------------------------------------------ #
    def _next_ticket_id(self) -> str:
        numbers = [int(r[0].split("-")[1]) for r in self.conn.execute(
            "SELECT ticket_id FROM interventions UNION SELECT ticket_id FROM tickets") if r[0].startswith("INC-")]
        return f"INC-{(max(numbers) if numbers else 100) + 1}"

    def audit_entries(self, limit: int = 50) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))]

    def tickets(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM tickets ORDER BY created_at")]


def request_id() -> str:
    return uuid.uuid4().hex[:12]
