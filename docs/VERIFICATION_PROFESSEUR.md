# Fiche de vérification — où est CHAQUE point (à ouvrir devant le professeur)

**Dans VS Code** : `Ctrl+P` + nom du fichier → `Ctrl+G` + numéro de ligne. Si une ligne a bougé : `Ctrl+F` + le nom en gras.
**Tout prouver en une commande** : `.\run.ps1 verifier` (tests étiquette par étiquette + bilan OK / ÉCHEC) et `.\run.ps1 evaluation` (150 scénarios).

---

## ÉTAT ACTUEL (figure « Pipeline RAG multimodal réalisé »)

| Point de la figure | Fichier : ligne | Ce que c'est |
|---|---|---|
| Manuel SAN pédagogique | `data/raw/SAN-MAN-001_Manuel_Maintenance_SAN.pdf` | le SEUL document de l'application |
| Extraction PyMuPDF (texte, tableaux, images, métadonnées) | `maintidoc/ingestion/backends.py:110` **`read_with_pymupdf`** ; tableaux `:98` **`_table_rows`** | PyMuPDF lit texte (police, position), tableaux, images ; pdfplumber en secours (`:163`) |
| Préparation textuelle : chunking, OCR si besoin, provenance | `maintidoc/ingestion/structurer.py:129` **`Structurer`** ; OCR `maintidoc/ingestion/ocr.py:80` **`ocr_page`** | découpage en sections / paragraphes / tableaux / figures, provenance dans chaque élément |
| Préparation visuelle : schémas PNG, image originale, métadonnées | `structurer.py` (figures + légendes) ; images dans `data/processed/figures/` + archivage dans `data/files` (`stores/file_store.py`) | l'image originale reste disponible pour le VLM |
| LlamaIndex + BGE-M3 | `maintidoc/indexing/embedders.py:40` **`BGEM3TextEmbedder`** ; LlamaIndex : `maintidoc/retrieval/adapters.py:44` **`make_llamaindex_retriever`** ; LangChain `:25` | BGE-M3 encode le texte ; l'index est exposé à LlamaIndex et LangChain (test `test_llamaindex_adapter`) |
| CLIP | `maintidoc/indexing/embedders.py:98` **`ClipImageEmbedder`** | encode les images (et les requêtes texte → image) |
| Index textuel / Index visuel | `maintidoc/stores/base.py:26` **`KINDS = ("text", "image")`** | deux collections séparées |
| Fusion RRF | `maintidoc/retrieval/rrf.py:20` **`reciprocal_rank_fusion`** | score = Σ poids / (60 + rang) |
| Paquet de preuves (passages, tableaux, schémas, pages) | `maintidoc/retrieval/evidence.py:20` **`select_evidence`** | les preuves envoyées au modèle |
| Qwen via Ollama (VLM, images originales transmises) | `maintidoc/generation/ollama_client.py:22` **`OllamaClient`** ; modèle `maintidoc/config.py:109` ; images envoyées `maintidoc/agent/nodes.py` (dans `generate`, `images = [photo] + figures`) | le nom du modèle se change dans `.env` : `OLLAMA_MODEL` |
| Réponse JSON sourcée (status, answer, citations, uncertainties) | `maintidoc/schemas.py:157` **`AgentResponse`** ; citations `:97` **`Citation`** | schéma Pydantic validé |
| Vérification structurelle des citations | `maintidoc/retrieval/citations.py:67` **`validate_citations`** | |
| Notebook Jupyter / Streamlit | `notebooks/MaintiDoc_etapes_0_a_4.ipynb`, `notebooks/MaintiDoc_etapes_5_a_7.ipynb`, `app/streamlit_app.py` | |

---

## ÉTIQUETTE 1 — Industrialiser le stockage vectoriel

| Point | Fichier : ligne | Preuve |
|---|---|---|
| remplacer les index locaux | `maintidoc/stores/base.py:69` **`class VectorStore`** (méthodes `create`, `ensure`, `upsert`, `delete`, `hashes`, `search`) ; choix `maintidoc/stores/__init__.py:11` **`create_store`** | `test_local_store_contract` |
| PGVector ou Qdrant | `maintidoc/stores/pgvector_store.py:24` **`PgVectorStore`** (`CREATE EXTENSION vector` l.35) ; `maintidoc/stores/qdrant_store.py:51` **`QdrantStore`** | `test_qdrant_store_contract`, `test_pgvector_store_contract` (Docker) |
| séparation index textuel / visuel | `maintidoc/stores/base.py:26` **`KINDS`** | `test_separate_text_and_image_collections` |
| métadonnées et provenance | `maintidoc/schemas.py:22` **`class Element`** (révision, page, label, section, groupes, équipement, fichier source, empreinte) ; filtre dans la base `base.py:39` **`SearchFilter`** | `test_provenance_metadata` |
| persistance et mise à jour | `maintidoc/stores/registry.py:39` **`DocumentRegistry`** ; `maintidoc/indexing/sync.py:75` **`sync_corpus`** : `:94` fichier inchangé, `:102` droits modifiés, `:145` éléments disparus supprimés ; `:162` archivage des fichiers | `test_incremental_sync`, `test_stale_elements_are_deleted` ; `python scripts/index.py` ×2 → « inchangé » |

## ÉTIQUETTE 2 — Améliorer la recherche

| Point | Fichier : ligne | Preuve |
|---|---|---|
| recherche hybride texte + image | `maintidoc/retrieval/retriever.py:113` **`search`** : `:138` dense, `:140` BM25 (`bm25.py:19`), `:136` image depuis texte, `:140` image depuis photo, `:149` fusion RRF | `test_hybrid_beats_baseline_on_short_codes` ; `python scripts/evaluate.py` |
| reranker multilingue | `maintidoc/retrieval/reranker.py:20` **`CrossEncoderReranker`** (bge-reranker-v2-m3), `:39` repli lexical, `:73` **`create_reranker`** | `test_reranker_scores_and_evidence_notes` |
| gestion des tableaux et OCR | `maintidoc/ingestion/structurer.py:217` **`_add_table`** (tableau entier + ligne par ligne) ; `maintidoc/ingestion/ocr.py:65` **`ocr_png`** (2 passes) et `:80` **`ocr_page`** (pages scannées) | `test_alarm_table_and_rows`, `test_scanned_page_is_ocred` |
| meilleure sélection des preuves | `maintidoc/retrieval/evidence.py:20` **`select_evidence`** | `test_index_rows_are_penalised`, `test_photo_guarantees_a_figure` |
| validation des citations | `maintidoc/retrieval/citations.py:49` **`check_support`**, `:67` **`validate_citations`** | `test_citation_validation` |

## ÉTIQUETTE 3 — Orchestration agentique

| Point | Fichier : ligne | Preuve |
|---|---|---|
| LangChain + LangGraph | `maintidoc/agent/graph.py:69` **`build_graph`** (11 nœuds, l.72-82) ; LangChain `maintidoc/agent/llm.py:4-6` (`ChatPromptTemplate`, `PydanticOutputParser`) | `svc.graph_mermaid()` ; `test_langchain_adapter` |
| état et transitions | `maintidoc/agent/state.py:15` **`AgentState`** ; transitions conditionnelles `graph.py:85` | trace de chaque réponse |
| boucles contrôlées | `maintidoc/agent/nodes.py:468` **`verify`** (retour vers `retrieve`, max `:492`) ; budgets `:123` **`_can_call_llm`**, `:127` **`_can_call_mcp`** | `test_controlled_loop_with_llm`, `test_llm_budget_enforced` |
| clarification si besoin | `maintidoc/agent/nodes.py:269-279` (photo illisible, photo sans code, switch A/B, équipement) ; `:391` hors sujet, `:401` code inconnu, `:411` sources contradictoires | `test_photo_without_code_asks_clarification` |
| stratégie outillée | `maintidoc/agent/nodes.py:202` **`analyze_request`** (plan d'outils `:284`) | `test_tool_strategy_and_history` |

## ÉTIQUETTE 4 — Connecter MCP

| Point | Fichier : ligne | Preuve |
|---|---|---|
| get_equipment_history() | `maintidoc/mcp_server/server.py:74` → règles `maintidoc/mcp_server/service.py:135` | `test_history_seeded_from_manual` |
| get_open_tickets() | `server.py:83` → `service.py:145` | scénarios MC18-19 |
| create_ticket(...) | `server.py:92` → `service.py:156` | `test_real_mcp_stdio_roundtrip`, `test_real_mcp_http_service` |
| validation humaine obligatoire | interruption `maintidoc/agent/nodes.py:559` **`await_approval`** (`interrupt(` l.564) ; jeton lié à l'utilisateur ET au contenu `maintidoc/security/tokens.py:100` **`ticket_content_hash`**, `:107` **`issue_approval`**, `:115` **`verify_approval`** ; contrôle serveur `service.py:113` **`_authorize`** | `test_human_in_the_loop_ticket`, `test_persistent_checkpointer_survives_restart` |
| idempotence et traçabilité | clé UNIQUE `service.py:61` (`idempotency_key`), doublon évité `:174-177` ; journal `service.py:104` **`_audit`** | `test_idempotence_no_duplicate`, `test_audit_trail` |

## ÉTIQUETTE 5 — Sécurité et gouvernance

| Point | Fichier : ligne | Preuve |
|---|---|---|
| authentification | `maintidoc/security/users.py:107` **`login`** (mot de passe PBKDF2 `:71`, verrouillage `:82`) → JWT `maintidoc/security/tokens.py:85` **`issue_identity`**, `:92` **`verify_identity`** ; révocation `users.py:165` ; API `maintidoc/api/main.py:100` | `test_login_password_and_jwt_claims`, `test_bruteforce_lockout`, `test_logout_revokes_token` |
| autorisation / RBAC | `config/rbac.yaml` ; `maintidoc/security/users.py:210` **`can`**, `:218` **`require`** ; contrôle sur chaque endpoint `maintidoc/api/backend.py` | `test_rbac_matrix`, `test_rbac_on_endpoints` |
| contrôle d'accès documentaire | `config/document_acl.yaml` ; `maintidoc/security/acl.py:57` **`apply_policy`** (ingestion), filtre dans la base `stores/base.py:39`, re-contrôle `acl.py:76` **`filter_hits`** (appelé `retriever.py:166`), ouverture `api/backend.py:153` **`element`** / `:164` **`figure_bytes`** | `test_no_cross_group_leak`, `test_document_access_control_at_opening` |
| protection contre prompt injection | `maintidoc/security/injection.py:22` motifs, `:69` **`scan`**, `:100` **`neutralize`** (OCR), `:113` **`sanitize_tool_result`** (MCP), `:131` **`spotlight`**, `:138` **`guard_output`** ; prompt `prompts/answer_v2.yaml` | `test_poisoned_document_is_quarantined`, `test_ocr_injection_in_photo_is_neutralized`, `test_mcp_response_injection_is_neutralized` |
| journalisation minimale | `maintidoc/security/audit.py:45` **`AuditLogger`** (métadonnées seules), `:31` **`redact`**, `:84` **`purge_old`** (30 jours) | `test_audit_has_metadata_only`, `test_audit_retention` |
| gestion des secrets | `maintidoc/security/secrets.py:29` **`read_secret`** (`*_FILE` Docker / env), `:51` **`check_secrets`** ; `scripts/setup_env.py` ; `.gitignore` ; CI gitleaks | `test_secrets_rules`, `test_gitignore_excludes_secrets` |

## ÉTIQUETTE 6 — Évaluation et fine-tuning ciblé

| Point | Fichier : ligne | Preuve / résultat |
|---|---|---|
| jeu de test multi-scénarios | `maintidoc/evaluation/dataset.py:376` **`build`** → `data/eval/scenarios.jsonl` (150) + `data/eval/photos/` | `test_scenario_set_matches_subject` (40/30/20/20/20/20) |
| Recall@5, nDCG@5, MRR@10 | `maintidoc/evaluation/metrics.py:55` **`recall_at_k`**, `:69` **`ndcg_at_k`**, `:62` **`mrr_at_k`** | 0,984 / 0,766 / 0,910 |
| exactitude des réponses | `metrics.py:86` **`exactness`** ; `maintidoc/evaluation/runner.py:43` **`ScenarioRunner`** | 0,972 |
| qualité des citations | `runner.py` (validité, soutien, élément attendu cité) | validité 1,0 ; soutien 0,953 (objectif ≥ 0,90) |
| adaptation du reranker | données `maintidoc/evaluation/reranker_data.py:102` **`build_triples`** (séparation `:31`) ; modèle `maintidoc/retrieval/learned_reranker.py:133` **`train_feature_reranker`**, calibration `:100` ; cross-encoder GPU `scripts/finetune_reranker.py:64` | nDCG@5 test : 0,56 → 0,73 → 0,95 |
| analyse des erreurs | `runner.py:187` **`summarize`**, `:257` **`markdown_report`** → `docs/rapports/RAPPORT_EVALUATION.md`, `docs/rapports/RAPPORT_FINE_TUNING.md` | 2 échecs expliqués |

## ÉTIQUETTE 7 — Déploiement et produit final

| Point | Où |
|---|---|
| Docker Compose | `docker-compose.yml` (postgres/pgvector, ollama, mcp, api, ui, mlflow ; profils monitoring, bots, qdrant), `docker-compose.gpu.yml` (option NVIDIA), `Dockerfile` |
| MLflow | `maintidoc/observability/tracking.py:32` **`log_run`** ; service `mlflow` |
| monitoring et observabilité | `maintidoc/observability/metrics.py:33` **`Registry`** ; `maintidoc/api/main.py:233` `/metrics` ; `docker/monitoring/` (Prometheus, alertes, Grafana) |
| application web finalisée | `app/streamlit_app.py` ; onglet **« 🔎 Étiquettes (démonstration) »** (État actuel, 1 stockage, 2 recherche pas à pas, 3 graphe avec chemin parcouru, 4 outils MCP + journal, 5 contrôles de sécurité en direct, 6 évaluation, 7 état réel des services, objectif final) : `maintidoc/api/demo.py`, `tests/test_demo_etiquettes.py` ; **import d'un autre PDF** (le manuel du professeur reste le document par défaut ; PDF importé privé à son auteur, identifiant `IMP-…`, gouvernance anti-injection, retrait possible) : `maintidoc/ingestion/uploads.py`, `api/backend.py` **`upload_document`**, API `POST /documents/upload` | `tests/test_import_pdf.py`, `test_api_pdf_upload_controls` |
| client Telegram / Discord | `frontends/telegram_bot.py`, `frontends/discord_bot.py`, `frontends/common.py` |
| client WhatsApp + **appel vocal** | `frontends/whatsapp/server.py` (webhook, simulateur), `assistant.py` (conversation), `calls.py` **`CallSession`** (appel WebRTC), `speech.py` (voix locale), `maintidoc/security/link_codes.py` ; guide `docs/WHATSAPP.md` ; `tests/test_whatsapp.py` (`test_full_voice_call`) |
| interface Gradio (figure d'architecture) | `frontends/gradio_app.py` |
| documentation et soutenance | `README.md`, `docs/` (GUIDE_ETIQUETTES, ARCHITECTURE, SECURITE, FICHE_LIMITES, DEPLOIEMENT, SOUTENANCE, cette fiche) |

## OBJECTIF FINAL

| Exigence | Démonstration |
|---|---|
| assistant multimodal de maintenance | Streamlit : photo `data/eval/photos/san_AL-01.png` + « Que signifie le code affiché ? » |
| réponses sourcées et explicables | citations page + élément (FIG-04 affichée), trace, incertitudes |
| consultation de l'historique | « Le disque B03 a-t-il un antécédent ? » → MCP → INC-117 |
| tickets préparés puis validés humainement | « Alarme AL-01 sur la fabric A : prépare un ticket » → approuver → INC-215 |
| prototype reproductible et démontrable | `docker compose up`, `scripts/demo.py`, tests, CI |

---

## CONFORMITÉ AU SUJET (PDF du professeur), section par section

| § | Exigence | Où |
|---|---|---|
| 1 | aide documentaire, ne pilote rien | refus des actions dangereuses `agent/nodes.py` (`dangerous`) ; `docs/FICHE_LIMITES.md` |
| 2 | utilisateurs fictifs, tickets fictifs, 2 familles | `config/users.yaml` ; famille 2 dans `tests/corpus_test/` |
| 3 | FastAPI auth, LangGraph, RAG LangChain, VLM poids ouverts, Qdrant, BGE-M3, CLIP, PyMuPDF + OCR, **PostgreSQL**, Streamlit, MLflow, Docker | `api/main.py`, `agent/graph.py`, `retrieval/adapters.py`, `generation/ollama_client.py`, `stores/`, `indexing/embedders.py`, `ingestion/`, `app/`, `observability/tracking.py`, `docker-compose.yml` |
| 4.1 | éléments : document, version, page, élément, équipement, groupes | `schemas.py:22` |
| 4.2 | 1 identité → 2 recherche texte+image → 3 RRF → 4 rerank → 5 extraits+images au VLM → 6 vérif. références ; contrôle à l'ouverture ; référence qui soutient | `nodes.py:151` → `retriever.py:113` → `:157` → `reranker.py` → `nodes.py` (`generate`) → `citations.py:67` ; `api/backend.py:164` ; `citations.py:49` |
| 5 | reranker, 800-1 500 exemples, négatifs difficiles, séparation, 3 comparaisons, nDCG/MRR + réponses | `docs/rapports/RAPPORT_FINE_TUNING.md` (1 088 exemples) |
| 6 | workflow + 3 outils MCP + autorisations à chaque appel + approbation exacte + idempotence | étiquettes 3 et 4 ci-dessus |
| 7 | prompts versionnés (`answer_v1`, `visual_analysis_v1`, `evidence_check_v1`, `ticket_draft_v1`) ; Pydantic ; versions **modèle, prompt, reranker, index** | `prompts/` ; `schemas.py:157` ; `nodes.py:660` **`versions`** + `:669` **`index_version`** |
| 8 | sources / observations / hypothèses ; clarification (photo illisible, aucune source, contradiction, risque) ; **pas de % de confiance inventé** | `nodes.py:269-279`, `:391`, `:401`, `:411` ; refus sourcé ; aucun pourcentage dans `AgentResponse` |
| 9 | secrets, données perso, contrôle documentaire, outils, documents non fiables, injection, actions sensibles, journal ; **budgets** : 3 MCP, 6 modèle, 60 s, **taille image, contexte, tokens générés**, quotas, GPU | étiquette 5 ; budgets `config.py` (`max_llm_calls`, `max_mcp_calls`, `max_seconds`, `max_image_bytes`, `max_image_pixels`, **`num_ctx`, `max_output_tokens`, `max_source_chars`**), `security/quotas.py:18` |
| 9 | test d'injection représentatif | `tests/corpus_test/SAN-NOTE-004` ; `test_document_injection_end_to_end` |
| 10 | 150 scénarios, tous les indicateurs, objectifs (≥ 90 % citations, 0 création sans approbation, 0 fuite, p95 < 30 s) | `docs/rapports/RAPPORT_EVALUATION.md` ; `scripts/check_regression.py` |
| 11 | 8 points MLOps | `docs/DEPLOIEMENT.md` §2 |
| 13 | 6 livrables | 1 `docs/ARCHITECTURE.md` · 2 dépôt + README · 3 prototype · 4 `docs/rapports/RAPPORT_*` · 5 `docs/FICHE_LIMITES.md` · 6 `docs/SOUTENANCE.md` + `scripts/demo.py` |
| 14 | 7 démonstrations | `docs/SOUTENANCE.md` |

---

## Écarts assumés (à dire honnêtement si le professeur demande)

| Sujet | Réalité du projet | Réponse |
|---|---|---|
| « 30 à 50 documents » | le professeur fournit **1** manuel ; l'application n'utilise que lui ; 3 documents fictifs servent aux tests | le pipeline est générique (`scripts/index.py` indexe tout PDF déposé dans `data/raw`) |
| « Qwen2.5-VL-7B, Transformers / vLLM » (sujet) et « Qwen3.8 via Ollama » (état actuel) | modèle par défaut **`qwen3.8:27b`** servi par **Ollama** (vision, poids ouverts) ; il occupe ~18 Go : sur un PC 8 Go, `.\run.ps1 ollama` prend un modèle Qwen plus léger déjà téléchargé et l'indique | `OLLAMA_MODEL` dans `.env` ; `scripts/configure_ollama.py` ; sans modèle : réponses extractives citées |
| « PostgreSQL pour les métadonnées » | en Docker : vecteurs + métadonnées dans PostgreSQL (PGVector) ; en local : registre SQLite | `MAINTIDOC_VECTOR_BACKEND=pgvector` |
| « MinIO pour les fichiers » (colonne « Choix possible ») | non retenu : les étiquettes ne le demandent pas ; le PDF original et les images sont archivés dans `data/files` (volume persistant en Docker), versionnés par révision | `maintidoc/stores/file_store.py` (interface `FileStore` : un stockage objet peut être ajouté sans toucher au reste) |
| « chiffrement » | délégué à l'hébergement (volumes chiffrés, TLS par reverse proxy) | `docs/SECURITE.md` |
| GPU 24 Go | non mesuré (pas de GPU disponible pendant le développement) | à valider par benchmark, comme le dit le sujet §11 |
| chiffres | mesurés en mode hors-ligne (sans BGE-M3/CLIP/Qwen) | à relancer avec les modèles : `python scripts/run_evaluation.py` |
