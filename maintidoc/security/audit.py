"""Journalisation minimale et traçabilité (Étape 5) — sujet §9 :
« Métadonnées techniques et événements d'accès ; aucun contenu brut par défaut ».

Chaque événement est une ligne JSON (data/logs/audit.jsonl) :
  ts, event, request_id, user_id, role, outcome, latency_ms, status, documents cités, compteurs, raison du refus,
  question_sha256 (empreinte, pour relier des événements sans conserver la question).
Le contenu (question / réponse) n'est journalisé QUE si MAINTIDOC_LOG_CONTENT=true (débogage), et toujours
après masquage des secrets, jetons JWT et données personnelles.
Conservation : purge_old() supprime les événements plus vieux que MAINTIDOC_LOG_RETENTION_DAYS.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from .privacy import scrub_pii
from .secrets import secret_values

JWT_RE = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b")
BEARER_RE = re.compile(r"(?i)\b(bearer|token|password|mot de passe|secret)\s*[:=]?\s*\S+")
EVENTS = {"login", "link_code_created", "link_channel", "logout", "ask", "decision", "access_denied", "document_access", "injection_detected",
          "quota_exceeded", "ingest", "upload_document", "remove_document", "evaluation", "error", "tool_call"}


def redact(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    for s in secret_values():
        text = text.replace(s, "[secret]")
    text = JWT_RE.sub("[jwt]", text)
    text = BEARER_RE.sub(lambda m: f"{m.group(1)} [masqué]", text)
    return scrub_pii(text)[0]


def sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


class AuditLogger:
    def __init__(self, path: Path, log_content: bool = False, retention_days: int = 30) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.log_content = log_content
        self.retention_days = retention_days
        self._lock = threading.Lock()

    def log(self, event: str, *, user: Optional[dict] = None, outcome: str = "ok", request_id: Optional[str] = None,
            question: Optional[str] = None, answer: Optional[str] = None, **fields: Any) -> dict:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event if event in EVENTS else "error",
            "request_id": request_id,
            "user_id": (user or {}).get("user_id"),
            "role": (user or {}).get("role"),
            "outcome": outcome,
        }
        if question is not None:
            record["question_sha256"] = sha(question)
            record["question_chars"] = len(question)
        if self.log_content:  # désactivé par défaut
            record["question"] = redact(question)
            record["answer"] = redact(answer)
        for k, v in fields.items():
            record[k] = redact(v) if isinstance(v, str) else v
        with self._lock, self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return record

    def entries(self, limit: int = 200, event: Optional[str] = None) -> list[dict]:
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        rows = [json.loads(l) for l in lines if l.strip()]
        if event:
            rows = [r for r in rows if r.get("event") == event]
        return rows[-limit:]

    def purge_old(self, days: Optional[int] = None) -> int:
        """Durée de conservation : supprime les événements trop anciens. Renvoie le nombre supprimé."""
        days = self.retention_days if days is None else days
        if not self.path.exists():
            return 0
        limit = datetime.now(timezone.utc) - timedelta(days=days)
        with self._lock:
            rows = [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
            keep = [r for r in rows if datetime.fromisoformat(r["ts"]) >= limit]
            self.path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep), encoding="utf-8")
        return len(rows) - len(keep)


class Timer:
    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.ms = round((time.perf_counter() - self.t0) * 1000, 1)
        return False
