# MaintiDoc — Assistant documentaire multimodal et agentique pour la maintenance

Projet intégrateur d'IA générative multimodale.

MaintiDoc répond aux questions d'un technicien (texte + photo) à partir des manuels autorisés, en citant **la page et
l'élément exact**. Il consulte l'historique des interventions via **MCP**, prépare un **brouillon de ticket** et ne le
crée qu'après **validation humaine**. Il ne pilote aucun équipement et ne remplace pas un technicien habilité.

```
Interfaces : Streamlit · Gradio · WhatsApp (+ appel vocal) · Telegram · Discord ──► API FastAPI (JWT, RBAC, quotas, audit, /metrics)
                                                   │
                                        Workflow LangGraph (11 nœuds, budgets, interruption humaine)
                     ┌────────────────────────────┼─────────────────────────────┐
           RAG multimodal hybride          Qwen-VL (Ollama)            Client MCP ──► Serveur MCP (service séparé)
  BGE-M3 + BM25 + CLIP ─ RRF ─ reranker    réponse JSON validée          historique · tickets ouverts · create_ticket
  PGVector / Qdrant (texte ≠ image)        (repli extractif)             (identité + approbation revérifiées)
  data/files (PDF et images originales)
                     └──────────── vérification des citations · anti-injection · contrôle de sortie ───────────┘
```

## 1. Lancer le projet

**Le plus simple sous Windows :** double-cliquer sur **`LANCER.bat`**, ou taper `.\LANCER.bat` dans le terminal de VS Code.
La première fois, il installe tout (Python 3.12 ou 3.13 requis) ; ensuite, il lance directement l'application, arrête une
ancienne version restée ouverte et choisit un autre port si besoin. Sur Mac : `make tout`.

Commande par commande : **`run.ps1`** (Windows) ou **`make`** (macOS / Linux).

```powershell
.\run.ps1 installer     # une seule fois : .venv, dépendances, secrets (.env et secrets/ ne sont jamais commités)
.\run.ps1 indexer       # extraction du manuel + base vectorielle
.\run.ps1 voix          # une fois : voix de l'assistante (environ 560 Mo)
.\run.ps1 tout          # TOUT lancer : API + assistante vocale + application web
.\run.ps1 app           # (ou) application web seule  -> http://localhost:8501   (compte : tech.amine / Amine-Demo-2026)
```

Dans l'application, l'onglet **« 🔎 Étiquettes (démonstration) »** montre en direct l'état actuel, les étiquettes
1 à 7 et l'objectif final : éléments extraits du PDF (texte, tableaux, figures), base vectorielle (index texte / image séparés, registre,
métadonnées), recherche pas à pas (dense, BM25, image, RRF, reranker, preuves), chemin parcouru dans le graphe
LangGraph appels réels aux outils MCP avec leur journal, contrôles de
sécurité exécutés à la demande, indicateurs d'évaluation et état réel des services.

Sur **macOS / Linux**, les mêmes commandes s'écrivent `make installer`, `make indexer`, `make app`…

| Commande | Rôle |
|---|---|
| `.\run.ps1 demo` | joue les scénarios de soutenance du sujet (§14) dans le terminal |
| `.\run.ps1 verifier` | tests **étiquette par étiquette** avec un bilan OK / ECHEC |
| `.\run.ps1 tests` | tous les tests automatiques |
| `.\run.ps1 evaluation` | 150 scénarios + garde-fou de non-régression → `docs/rapports/RAPPORT_EVALUATION.md` |
| `.\run.ps1 finetuning` | fine-tuning du reranker et comparaison sans / d'origine / adapté → `docs/rapports/RAPPORT_FINE_TUNING.md` |
| `.\run.ps1 api` · `.\run.ps1 mcp` | API FastAPI (`/docs`) · serveur MCP en HTTP |
| `.\run.ps1 gradio` | interface Gradio → http://localhost:7860 (API lancée) |
| `.\run.ps1 tout`, onglet **Appel & Assistante (Telegram, WhatsApp)** | **Assistante avec avatar** : l'appeler, être appelé par elle, sur le PC ou sur un téléphone du même Wi-Fi ([guide](docs/WHATSAPP.md)) |
| `.\run.ps1 voix` puis `.\run.ps1 whatsapp` | **WhatsApp** : messages, photos, notes vocales et **appel vocal**, avec simulateur → http://localhost:8002/simulateur ([guide](docs/WHATSAPP.md)) |
| `TELEGRAM.bat` (ou `make telegram`) | **bot Telegram** : texte, photo, message vocal avec réponse parlée, tickets ([guide](docs/TELEGRAM.md)) |
| `.\run.ps1 discord` | client Discord (jeton dans `.env`) |
| `.\run.ps1 docker` | plateforme complète (PostgreSQL/PGVector, Ollama, MCP, API, interface, MLflow) |

**Réponses rédigées par le modèle (Ollama)** : installez Ollama et un modèle (ex. `ollama pull qwen3.5:4b`), puis
`.\run.ps1 ollama` — le script détecte le modèle, vérifie s'il lit les images, règle les délais pour un
processeur (sans GPU) dans `.env` et fait un essai. Sans modèle, MaintiDoc répond en mode extractif (citations exactes).

Par défaut, le mode **rapide** n'a besoin d'aucun téléchargement de modèle (TF-IDF + reranker lexical). Ajoutez
**`-Modeles`** pour BGE-M3, CLIP, bge-reranker et Qdrant (paramètres de `.env`). Le modèle vision-langage est servi par
Ollama : **`ollama pull qwen3.8:27b`** (Qwen3.8, demandé par l'état actuel ; ~18 Go ; nom réglable par `OLLAMA_MODEL`). OCR : Tesseract avec la langue française.

## 2. Corpus

- **Application** : uniquement le manuel fourni, `data/raw/SAN-MAN-001_Manuel_Maintenance_SAN.pdf`.
- **PDF importés** : depuis l'application (« Importer un autre manuel PDF »), un technicien ou un responsable peut
  ajouter un PDF. Il s'ajoute à la recherche **sans remplacer le manuel par défaut**, n'est visible que par son
  auteur (`data/uploads/`), reçoit un identifiant `IMP-…` et passe par les mêmes contrôles (données personnelles,
  anti-injection). Il peut être retiré à tout moment.
- **Tests et évaluation** : `tests/corpus_test/` (documents fictifs : 2ᵉ famille d'équipements — switch Fibre Channel,
  note confidentielle de la direction, note de terrain contenant une injection). Ils sont indexés dans un index
  séparé (`data/eval_index`) et n'apparaissent jamais dans l'application.

## 3. Où trouver chaque étiquette

| Étiquette | Code | Tests |
|---|---|---|
| État actuel | `maintidoc/ingestion/`, `maintidoc/indexing/`, `maintidoc/retrieval/rrf.py`, `maintidoc/generation/`, `maintidoc/pipeline.py` | `tests/test_ingestion.py` |
| 1 — Stockage vectoriel | `maintidoc/stores/`, `maintidoc/indexing/sync.py` | `tests/test_step1_stores.py` |
| 2 — Recherche | `maintidoc/retrieval/` | `tests/test_step2_retrieval.py` |
| 3 — Orchestration agentique | `maintidoc/agent/` | `tests/test_step3_agent.py` |
| 4 — MCP | `maintidoc/mcp_server/` | `tests/test_step4_mcp.py` |
| 5 — Sécurité et gouvernance | `maintidoc/security/`, `config/` | `tests/test_step5_security.py` |
| 6 — Évaluation et fine-tuning | `maintidoc/evaluation/`, `maintidoc/retrieval/learned_reranker.py`, `data/eval/` | `tests/test_step6_evaluation.py` |
| 7 — Déploiement et produit | `docker-compose.yml`, `docker-compose.gpu.yml`, `Dockerfile`, `docker/`, `maintidoc/api/`, `maintidoc/observability/`, `app/`, `frontends/`, `.github/` | `tests/test_step7_backend.py`, `tests/test_api.py`, `tests/test_whatsapp.py` |

Fichier et ligne de **chaque point** : [`docs/VERIFICATION_PROFESSEUR.md`](docs/VERIFICATION_PROFESSEUR.md).

## 4. Structure du dépôt

```
.
├── run.ps1 · Makefile              points d'entrée (Windows · macOS/Linux)
├── pyproject.toml                  métadonnées du projet, configuration pytest et ruff
├── requirements*.txt · constraints.txt
├── .env.example                    configuration (copiée en .env par « run.ps1 installer »)
├── Dockerfile · docker-compose.yml · docker/monitoring/   (Prometheus, alertes, Grafana)
├── .github/workflows/ci.yml        intégration continue (tests, secrets, dépendances, évaluation)
│
├── maintidoc/                      code source (paquet Python)
│   ├── config.py · schemas.py      configuration · schémas Pydantic (Element, AgentResponse…)
│   ├── pipeline.py                 chaîne RAG simple de l'état actuel (référence « avant agent »)
│   ├── ingestion/                  PyMuPDF / pdfplumber, structuration, OCR, gouvernance
│   ├── indexing/                   encodeurs BGE-M3 / CLIP, synchronisation incrémentale
│   ├── stores/                     bases vectorielles (Qdrant, PGVector, locale), registre, fichiers originaux
│   ├── retrieval/                  recherche hybride, BM25, RRF, rerankers, preuves, citations
│   ├── generation/                 client Ollama (modèle vision-langage)
│   ├── agent/                      graphe LangGraph : état, nœuds, LLM structuré, service
│   ├── mcp_server/                 serveur MCP (stdio + HTTP), règles métier, clients
│   ├── security/                   JWT, RBAC, contrôle documentaire, injection, audit, quotas, secrets
│   ├── evaluation/                 métriques, jeu de 150 scénarios, exécution, données du fine-tuning
│   ├── observability/              métriques Prometheus, suivi MLflow
│   └── api/                        API FastAPI (main.py) et sa logique (backend.py)
│
├── app/streamlit_app.py            application web
├── frontends/                      clients Gradio, Telegram, Discord et HTTP commun
│   └── whatsapp/                   messages, notes vocales, appel vocal WebRTC, simulateur
├── config/                         utilisateurs fictifs, rôles (RBAC), droits par document
├── prompts/                        prompts versionnés (answer, visual_analysis, evidence_check, ticket_draft)
├── scripts/                        indexation, démonstration, évaluation, fine-tuning, déploiement
├── notebooks/                      démonstration pas à pas (étapes 0-4 et 5-7)
├── tests/                          tests automatiques + corpus de test fictif
├── data/raw/                       corpus de l'application (manuel fourni)
├── data/eval/                      scénarios annotés, photos, données du reranker, résultats
├── models/reranker-adapted/        reranker adapté (fine-tuning)
└── docs/                           documentation, rapports d'évaluation
```

## 5. Résultats

Mesurés en mode rapide (sans BGE-M3, CLIP ni Qwen) ; à relancer avec les modèles (`-Modeles`) sur le matériel cible.

| Indicateur (sujet §10) | Valeur |
|---|---|
| Scénarios réussis | **148 / 150 (98,7 %)** |
| Recall@5 · nDCG@5 · MRR@10 | 0,984 · 0,766 · 0,910 |
| Exactitude des réponses · soutien des citations | 0,972 · 0,953 |
| Abstentions justifiées · réponses non fondées | 100 % · 0 % |
| Avec photo vs texte seul | 100 % vs 57 % |
| Fuites entre groupes · actions non approuvées · injections réussies | **0 · 0 · 0 / 20** |
| Fine-tuning du reranker (test séparé, nDCG@5) | sans 0,56 → d'origine 0,73 → **adapté 0,95** |

Détails : [`docs/rapports/RAPPORT_EVALUATION.md`](docs/rapports/RAPPORT_EVALUATION.md),
[`docs/rapports/RAPPORT_FINE_TUNING.md`](docs/rapports/RAPPORT_FINE_TUNING.md).

## 6. Comptes de démonstration (fictifs, désactivés en production)

| Identifiant | Mot de passe | Rôle | Groupes |
|---|---|---|---|
| `tech.amine` | `Amine-Demo-2026` | technicien | maintenance |
| `tech.nadia` | `Nadia-Demo-2026` | technicien | reseau (corpus de test) |
| `resp.sara` | `Sara-Demo-2026` | responsable | maintenance, reseau, direction |
| `invite.yanis` | `Yanis-Demo-2026` | invité | public |
| `admin.lina` | `Lina-Demo-2026` | admin | admin (sans accès aux contenus) |

## 7. Documentation

| Document | Contenu |
|---|---|
| [`docs/VERIFICATION_PROFESSEUR.md`](docs/VERIFICATION_PROFESSEUR.md) | chaque point de chaque étiquette → fichier : ligne → test ; conformité au sujet §1-§14 |
| [`docs/GUIDE_ETIQUETTES.md`](docs/GUIDE_ETIQUETTES.md) | explication détaillée de chaque point |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | cadrage, diagrammes, flux de données, risques (livrable 1) |
| [`docs/SECURITE.md`](docs/SECURITE.md) | modèle de menace, mesures, tests de sécurité |
| [`docs/FICHE_LIMITES.md`](docs/FICHE_LIMITES.md) | usages autorisés, risques, équipements couverts (livrable 5) |
| [`docs/DEPLOIEMENT.md`](docs/DEPLOIEMENT.md) | Docker Compose, MLflow, supervision, retour arrière |
| [`docs/WHATSAPP.md`](docs/WHATSAPP.md) | WhatsApp : simulateur, vrai numéro, fonctionnement de l'appel, sécurité |
| [`docs/SOUTENANCE.md`](docs/SOUTENANCE.md) | scénario de démonstration (livrable 6) |
| [`docs/rapports/`](docs/rapports/) | rapports d'évaluation et de fine-tuning (générés) |
