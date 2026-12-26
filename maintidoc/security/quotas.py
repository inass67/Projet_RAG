"""Quotas par utilisateur et plafond de consommation GPU (sujet §9, « Budgets du prototype »).

  - requêtes par minute (fenêtre glissante) et par jour ;
  - secondes de calcul modèle par jour (approximation du temps GPU : durée des appels au VLM).
En mémoire, par processus API : suffisant pour un prototype mono-instance (Redis en multi-instance).
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class QuotaExceeded(RuntimeError):
    pass


class QuotaManager:
    def __init__(self, per_minute: int, per_day: int, gpu_seconds_per_day: float) -> None:
        self.per_minute, self.per_day, self.gpu_per_day = per_minute, per_day, gpu_seconds_per_day
        self._minute: dict[str, deque] = defaultdict(deque)
        self._day: dict[str, tuple[str, int]] = {}
        self._gpu: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _today() -> str:
        return time.strftime("%Y-%m-%d")

    def check(self, user_id: str) -> None:
        now, today = time.time(), self._today()
        with self._lock:
            q = self._minute[user_id]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.per_minute:
                raise QuotaExceeded(f"Quota dépassé : {self.per_minute} requêtes par minute")
            day, n = self._day.get(user_id, (today, 0))
            n = n if day == today else 0
            if n >= self.per_day:
                raise QuotaExceeded(f"Quota journalier dépassé : {self.per_day} requêtes")
            gday, g = self._gpu.get(user_id, (today, 0.0))
            if gday == today and g >= self.gpu_per_day:
                raise QuotaExceeded("Plafond journalier de calcul modèle atteint")
            q.append(now)
            self._day[user_id] = (today, n + 1)

    def add_gpu_seconds(self, user_id: str, seconds: float) -> None:
        today = self._today()
        with self._lock:
            day, g = self._gpu.get(user_id, (today, 0.0))
            self._gpu[user_id] = (today, (g if day == today else 0.0) + seconds)

    def usage(self, user_id: str) -> dict:
        today = self._today()
        with self._lock:
            day, n = self._day.get(user_id, (today, 0))
            gday, g = self._gpu.get(user_id, (today, 0.0))
            return {"requests_today": n if day == today else 0, "per_day": self.per_day,
                    "per_minute": self.per_minute, "model_seconds_today": round(g if gday == today else 0.0, 1),
                    "model_seconds_per_day": self.gpu_per_day}
