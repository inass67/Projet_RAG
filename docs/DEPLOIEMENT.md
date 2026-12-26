# Déploiement et MLOps (étiquette 7)

## 1. Démarrer la plateforme

```bash
python scripts/setup_env.py                          # .env + secrets/ (identity, approval, metrics, grafana)
docker compose up -d --build                         # postgres, ollama, mcp, api, ui, mlflow
docker compose exec ollama ollama pull qwen3.8:27b
docker compose exec api python scripts/index.py --backend pgvector
docker compose --profile monitoring up -d            # Prometheus :9090, Grafana :3000 (admin / secrets/grafana_admin_password)
docker compose --profile bots up -d                  # Telegram, Discord, WhatsApp (secrets/ à remplir) et Gradio
```

| Service | URL | Rôle |
|---|---|---|
| ui | http://localhost:8501 | application web |
| api | http://localhost:8000/docs | API (documentation désactivée en production) |
| mcp | interne `http://mcp:8765/mcp` | serveur MCP séparé (identité dans l'en-tête à chaque appel) |
| gradio | http://localhost:7860 | interface Gradio (profil bots) |
| whatsapp | http://localhost:8002 | webhook WhatsApp et appels (profil bots, `docs/WHATSAPP.md`) |
| mlflow | http://localhost:5000 | expériences : évaluations, fine-tuning |
| prometheus / grafana | :9090 / :3000 | supervision et alertes |

**Mac (M1 à M4)** : dans Docker, Ollama n'utilise pas la puce graphique. Installez Ollama sur le Mac, puis :

```bash
ollama pull qwen3.8:27b
OLLAMA_DOCKER_URL=http://host.docker.internal:11434 docker compose up -d --build --scale ollama=0
```

**GPU NVIDIA** (Linux, Windows WSL2) : `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d`.

GPU 24 Go : cible pour une requête à la fois avec quantification (hypothèse à valider par benchmark, sujet §11).

## 2. Les 8 points MLOps du sujet (§11)

| # | Exigence | Réalisation |
|---|---|---|
| 1 | Figer dépendances, révisions de modèles, configurations | `constraints.txt` (versions testées), `scripts/freeze_env.py` → `requirements.lock` + `config/models.lock.yaml` (commit HF de chaque modèle, digest Ollama) ; configuration dans `config/` et `.env.example` |
| 2 | Tests unitaires, d'intégration et de sécurité automatisés | 135 tests (`tests/`), lancés par la CI (`.\run.ps1 tests`) |
| 3 | Contrôler secrets et dépendances en CI | gitleaks, bandit, pip-audit (`.github/workflows/ci.yml`), pre-commit |
| 4 | Versionner corpus, index, prompts, modèles adaptés | corpus de l'application dans `data/raw`, corpus de test dans `tests/corpus_test` (empreintes dans le registre), prompts `answer_v0/v1/v2`, reranker adapté avec métadonnées (`models/reranker-adapted`), versions jointes à chaque réponse (`versions`) |
| 5 | Expériences et métriques dans MLflow | `observability/tracking.py` (évaluation + fine-tuning) |
| 6 | Environnement de démonstration | Docker Compose |
| 7 | Surveiller erreurs, latences, consommation, refus d'accès | `/metrics` + Prometheus + alertes + Grafana ; onglet Supervision dans l'application |
| 8 | Retour à la version précédente | images `maintidoc:<version>` + `scripts/rollback.sh <version>` ; prompts et reranker réversibles par configuration ; données dans des volumes |

## 3. Publier une nouvelle version

```bash
python scripts/run_evaluation.py && python scripts/check_regression.py   # garde-fou qualité / sécurité
MAINTIDOC_VERSION=1.1.0 docker compose build && MAINTIDOC_VERSION=1.1.0 docker compose up -d
# régression observée (alerte TauxErreursEleve, LatenceP95Elevee) :
./scripts/rollback.sh 1.0.0
```

## 4. Production

`MAINTIDOC_ENV=production` : comptes de démo refusés, `/auth/demo-token` et `/docs` désactivés, démarrage refusé si un
secret manque. Placer un reverse proxy TLS (Caddy, Traefik, nginx) devant `api` et `ui` ; ne pas exposer `mcp`, `postgres`, `ollama`.
