"""Monitoring et observabilité (Étape 7) — sujet §11.7 « Surveiller erreurs, latences, consommation et refus d'accès ».

Registre minimal au format d'exposition PROMETHEUS (texte), sans dépendance : GET /metrics est collecté par
Prometheus (docker/monitoring/prometheus.yml) et affiché par Grafana (tableau de bord fourni).

Métriques :
  maintidoc_requests_total{endpoint,status}            requêtes par statut de réponse de l'agent
  maintidoc_request_latency_seconds{endpoint}          histogramme des latences (p50 / p95 calculables)
  maintidoc_access_denied_total{reason}                refus d'accès (jeton, rôle, groupe, quota)
  maintidoc_injection_detected_total{source}           injections détectées (question, document, photo, mcp)
  maintidoc_llm_calls_total / maintidoc_mcp_calls_total consommation modèle / outils
  maintidoc_model_seconds_total                        temps de calcul modèle (approximation GPU)
  maintidoc_tickets_total{outcome}                     tickets créés / rejetés / doublons évités
  maintidoc_errors_total{kind}                         erreurs
  maintidoc_build_info{version,...}                    versions déployées (retour arrière)
"""
from __future__ import annotations

import threading
from bisect import bisect_left
from collections import defaultdict

BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60)


def _labels(labels: dict) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{str(v).replace(chr(34), "")}"' for k, v in sorted(labels.items()))
    return "{" + inner + "}"


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: dict[str, dict[tuple, float]] = defaultdict(lambda: defaultdict(float))
        self.hist: dict[str, dict[tuple, list]] = defaultdict(dict)
        self.help: dict[str, tuple[str, str]] = {}
        self.info: dict[str, str] = {}

    def inc(self, name: str, value: float = 1.0, help_: str = "", **labels) -> None:
        with self._lock:
            self.help.setdefault(name, ("counter", help_))
            self.counters[name][tuple(sorted(labels.items()))] += value

    def observe(self, name: str, value: float, help_: str = "", **labels) -> None:
        key = tuple(sorted(labels.items()))
        with self._lock:
            self.help.setdefault(name, ("histogram", help_))
            h = self.hist[name].setdefault(key, [[0] * len(BUCKETS), 0.0, 0])
            idx = bisect_left(BUCKETS, value)
            for i in range(idx, len(BUCKETS)):
                h[0][i] += 1
            h[1] += value
            h[2] += 1

    def set_info(self, **info: str) -> None:
        self.info = {k: str(v) for k, v in info.items()}

    def quantile(self, name: str, q: float, **labels) -> float:
        """Estimation d'un quantile à partir de l'histogramme (comme histogram_quantile de Prometheus)."""
        h = self.hist.get(name, {}).get(tuple(sorted(labels.items())))
        if not h or not h[2]:
            return 0.0
        target = q * h[2]
        for b, c in zip(BUCKETS, h[0]):
            if c >= target:
                return float(b)
        return float("inf")

    def render(self) -> str:
        lines = []
        with self._lock:
            if self.info:
                lines += ["# HELP maintidoc_build_info Versions déployées", "# TYPE maintidoc_build_info gauge",
                          f"maintidoc_build_info{_labels(self.info)} 1"]
            for name, series in self.counters.items():
                kind, help_ = self.help[name]
                lines += [f"# HELP {name} {help_}", f"# TYPE {name} counter"]
                lines += [f"{name}{_labels(dict(k))} {v}" for k, v in series.items()]
            for name, series in self.hist.items():
                kind, help_ = self.help[name]
                lines += [f"# HELP {name} {help_}", f"# TYPE {name} histogram"]
                for k, (counts, total, n) in series.items():
                    lab = dict(k)
                    for b, c in zip(BUCKETS, counts):
                        lines.append(f"{name}_bucket{_labels({**lab, 'le': b})} {c}")
                    lines.append(f"{name}_bucket{_labels({**lab, 'le': '+Inf'})} {n}")
                    lines.append(f"{name}_sum{_labels(lab)} {round(total, 6)}")
                    lines.append(f"{name}_count{_labels(lab)} {n}")
        return "\n".join(lines) + "\n"


METRICS = Registry()


def record_response(endpoint: str, response, latency_s: float) -> None:
    """Met à jour toutes les métriques à partir d'une réponse de l'agent (AgentResponse)."""
    METRICS.inc("maintidoc_requests_total", help_="Requêtes par statut", endpoint=endpoint, status=response.status)
    METRICS.observe("maintidoc_request_latency_seconds", latency_s, help_="Latence des requêtes", endpoint=endpoint)
    b = response.budgets or {}
    for key, metric in (("llm_calls", "maintidoc_llm_calls_total"), ("mcp_calls", "maintidoc_mcp_calls_total")):
        try:
            METRICS.inc(metric, float(str(b.get(key, "0/0")).split("/")[0]), help_=f"Appels ({key})")
        except ValueError:
            pass
    sec = response.security or {}
    for source, key in (("question", "question_injection"), ("photo", "photo_injection"),
                        ("mcp", "mcp_injection"), ("document", "quarantined_sources")):
        if sec.get(key) and sec.get(key) != "none":
            METRICS.inc("maintidoc_injection_detected_total", help_="Injections détectées", source=source)
    if response.status == "ticket_created":
        outcome = "doublon_evite" if (response.ticket or {}).get("duplicate") else "cree"
        METRICS.inc("maintidoc_tickets_total", help_="Tickets", outcome=outcome)
    elif response.status == "ticket_rejected":
        METRICS.inc("maintidoc_tickets_total", help_="Tickets", outcome="rejete")
    if response.status == "error":
        METRICS.inc("maintidoc_errors_total", help_="Erreurs", kind="agent")
