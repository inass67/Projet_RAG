"""Suivi des expériences (Étapes 6 et 7) : MLflow, avec repli fichier.

Chaque exécution (évaluation, fine-tuning du reranker, indexation) est associée aux versions du modèle, des prompts,
du reranker et de l'index (sujet §7) et enregistre ses paramètres, métriques et artefacts.
  - MLflow installé : run dans l'expérience « maintidoc » (MLFLOW_TRACKING_URI, ex. http://mlflow:5000 en Docker,
    sinon base SQLite locale mlruns/mlflow.db) ;
  - sinon : data/eval/runs/<horodatage>_<nom>/run.json (même contenu, relisible et comparable).
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Optional

from ..config import ROOT


def _flatten(d: dict, prefix: str = "") -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in d.items():
        key = f"{prefix}{k}".replace("@", "_at_")
        if isinstance(v, dict):
            out.update(_flatten(v, f"{key}."))
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and v is not None:
            out[key] = float(v)
    return out


def log_run(name: str, params: dict[str, Any], metrics: dict, artifacts: Optional[list[Path]] = None,
            experiment: str = "maintidoc") -> dict:
    flat = _flatten(metrics)
    try:
        import mlflow

        uri = os.environ.get("MLFLOW_TRACKING_URI")
        if not uri:  # sans serveur : base SQLite locale (MLflow 3 refuse désormais le dossier de fichiers ./mlruns)
            local = ROOT / "mlruns"
            local.mkdir(exist_ok=True)
            uri = f"sqlite:///{(local / 'mlflow.db').as_posix()}"
        mlflow.set_tracking_uri(uri)
        if uri.startswith("sqlite") and mlflow.get_experiment_by_name(experiment) is None:
            mlflow.create_experiment(experiment, artifact_location=(ROOT / "mlruns" / "artifacts").as_uri())
        mlflow.set_experiment(experiment)
        with mlflow.start_run(run_name=name) as run:
            mlflow.log_params({k: str(v)[:250] for k, v in params.items()})
            mlflow.log_metrics(flat)
            for a in artifacts or []:
                if Path(a).exists():
                    mlflow.log_artifact(str(a))
        return {"backend": "mlflow", "tracking_uri": uri, "run_id": run.info.run_id}
    except Exception as exc:  # MLflow absent ou serveur injoignable : une évaluation terminée n'est jamais perdue
        if not isinstance(exc, ImportError):
            print(f"[ATTENTION] MLflow indisponible ({exc.__class__.__name__}) : résultats gardés dans data/eval/runs/")
        run_dir = ROOT / "data" / "eval" / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}_{name}"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "run.json").write_text(json.dumps({"name": name, "params": params, "metrics": flat},
                                                     ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        for a in artifacts or []:
            if Path(a).exists():
                shutil.copy(a, run_dir / Path(a).name)
        return {"backend": "file", "path": str(run_dir.relative_to(ROOT))}
