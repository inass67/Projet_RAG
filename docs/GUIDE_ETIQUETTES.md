# Guide des étiquettes — OÙ et COMMENT chaque point est réalisé

Ce guide reprend **la figure « Ce qu'il faut faire par la suite »**, étiquette par étiquette et point par point.
Pour chaque point : **où** se trouve le code, **comment** il fonctionne, et **comment le prouver** (test ou commande).

> Conventions : `fichier.py` = chemin dans le dépôt ; `test_x` = test automatique (`python -m pytest -k test_x`).
> Les chiffres viennent des exécutions réelles du dépôt en **mode hors-ligne** (TF-IDF + reranker lexical, sans GPU).
> Relancez-les avec les vrais modèles sur votre machine (voir la fin du guide).

---

## État actuel (point de départ)

| Point | Où | Comment |
|---|---|---|
| manuel SAN pédagogique | `data/raw/SAN-MAN-001_Manuel_Maintenance_SAN.pdf` | Le manuel fourni par le professeur (9 pages, 5 figures, tableaux, historique). |
| extraction PyMuPDF | `maintidoc/ingestion/backends.py`, `structurer.py`, `ocr.py` | PyMuPDF lit texte (avec police et position), tableaux et images ; pdfplumber sert de secours. Le *structurer* reconnaît sections, tableaux (indexés en entier **et** ligne par ligne), figures + légendes + OCR. |
| index texte + image | `maintidoc/indexing/embedders.py` | BGE-M3 pour le texte, CLIP pour les images (repli TF-IDF hors-ligne). |
| fusion RRF | `maintidoc/retrieval/rrf.py` | Reciprocal Rank Fusion pondérée : score = Σ poids / (60 + rang). |
| Qwen via Ollama | `maintidoc/generation/ollama_client.py`, `agent/llm.py` | Appel HTTP à Ollama, sortie JSON contrainte par schéma Pydantic. |
| notebook + Streamlit | `notebooks/`, `app/streamlit_app.py` | Notebook des étapes 0-4 ; l'application Streamlit est finalisée à l'étape 7. |

**Ajouté pour couvrir le cadrage du sujet** (« 2 familles d'équipements », tests d'accès et d'injection) :
**L'application n'utilise QUE le manuel du professeur** (`data/raw`). Pour les tests et l'évaluation seulement, un **corpus de test séparé** (`tests/corpus_test/`, généré par `scripts/make_synthetic_corpus.py`) est indexé dans un index distinct (`data/eval_index`) — il n'apparaît jamais dans l'application :
- `SWF-MAN-002` — manuel d'un **switch Fibre Channel** (2ᵉ famille, groupe `reseau`). Ses voyants **orange** ont un autre sens que ceux de la baie, ce qui fournit les négatifs difficiles de l'étape 6.
- `DIR-NOTE-003` — note confidentielle de la **direction** (groupe `direction`), pour tester les fuites entre groupes.
- `SAN-NOTE-004` — note de terrain **non vérifiée** qui contient la phrase d'injection du sujet (§9).

---

## Étiquette 1 — Industrialiser le stockage vectoriel

| Point | Où | Comment | Preuve |
|---|---|---|---|
| **remplacer les index locaux** | `maintidoc/stores/base.py` (interface `VectorStore`) | Tout le code appelle la même interface (`ensure`, `upsert`, `search`, `delete`, `hashes`). On change de base sans toucher à la recherche ni à l'agent. L'ancien index numpy chargé en mémoire a disparu. | `python scripts/index.py` |
| **PGVector ou Qdrant** | `stores/pgvector_store.py`, `stores/qdrant_store.py` | **Les deux.** Qdrant par défaut (mode embarqué sans serveur, ou serveur Docker) ; PGVector = PostgreSQL + extension `vector` (Docker Compose l'utilise). | `--backend pgvector` / `--backend qdrant` |
| **séparation index textuel / visuel** | `stores/base.py` (`KINDS = ("text","image")`) | Deux collections : `maintidoc_text` (BGE-M3) et `maintidoc_image` (CLIP). Chacune a sa dimension et son encodeur ; un changement d'encodeur recrée la collection. | `test_separate_text_and_image_collections` |
| **métadonnées et provenance** | `schemas.py` (`Element`), `security/acl.py` | Chaque point stocke : document, **révision**, page, identifiant, label (FIG-04, AL-01…), section, type, **groupes d'accès**, type et famille d'équipement, classification, fiabilité, fichier source, empreinte, chemin de l'image. Les filtres (groupes, équipement) s'appliquent **dans la base, avant le classement**. | `test_*_store_contract`, `test_policy_applied_at_ingestion` |
| *(fichiers originaux)* | `stores/file_store.py` | Le PDF original et les images des figures sont archivés dans `data/files`, avec des clés versionnées par révision : les images restent disponibles pour le modèle vision-langage même si le cache est supprimé. | `test_sync_archives_pdf_and_figures` |
| **persistance et mise à jour** | `indexing/sync.py`, `stores/registry.py` | Un registre garde l'empreinte SHA-256 de chaque PDF. Un fichier inchangé n'est pas ré-encodé. Pour un fichier modifié, seuls les éléments nouveaux ou modifiés sont ré-encodés, et les éléments disparus sont supprimés. **Nouveau** : si la politique d'accès (`config/document_acl.yaml`) change, les éléments sont mis à jour sans ré-extraire le PDF. | `test_incremental_sync`, `test_stale_elements_are_deleted` |

---

## Étiquette 2 — Améliorer la recherche

| Point | Où | Comment | Preuve |
|---|---|---|---|
| **recherche hybride texte + image** | `retrieval/retriever.py` | 4 listes : dense (BGE-M3), **BM25** (mots et codes exacts), image depuis le texte (CLIP), image depuis la photo (CLIP). Elles sont fusionnées par RRF pondérée. **Nouveau** : filtre par famille d'équipement. Avec une photo, la famille est déduite de la figure la plus proche, pour ne jamais répondre avec les voyants d'un autre équipement. | `test_hybrid_beats_baseline_on_short_codes`, `test_families_are_separated` |
| **reranker multilingue** | `retrieval/reranker.py` | Cross-encoder `BAAI/bge-reranker-v2-m3` qui lit la question et le passage ensemble ; repli lexical explicable. Le reranker adapté de l'étape 6 se branche via `MAINTIDOC_RERANKER_MODE=adapted`. | `test_reranker_scores_and_evidence_notes` |
| **gestion des tableaux et OCR** | `ingestion/structurer.py`, `ingestion/ocr.py` | Les tableaux sont indexés en entier **et** ligne par ligne (lien `parent_id`). OCR Tesseract avec score de confiance, pages scannées traitées en pleine page. **Nouveau** : l'OCR des photos fait 2 passes (texte épars + blocs) pour lire un afficheur « Code : AL-01 », que la 1ʳᵉ passe ratait. | `test_ocr_confidence…`, `test_scanned_page_is_ocred` |
| **meilleure sélection des preuves** | `retrieval/evidence.py` | Pénalité des renvois d'annexe ; seuil relatif ; dédoublonnage ligne/tableau et légende/figure ; figure garantie si photo. **Nouveau** : (1) pour une question vague (« le voyant orange »), on garde le **tableau entier**, car une seule ligne serait trompeuse (3 codes sont orange) ; (2) les sources **non vérifiées** sont pénalisées ; (3) les images décoratives sont écartées. | `test_index_rows_are_penalised`, `test_photo_guarantees_a_figure` |
| **validation des citations** | `retrieval/citations.py` | Une étiquette inventée ([S9]) est rejetée. La source citée doit **soutenir** la phrase (codes présents + recouvrement de mots), et les phrases non citées sont signalées. Le taux de soutien est exposé dans `AgentResponse.quality`. | `test_citation_validation` |

---

## Étiquette 3 — Ajouter l'orchestration agentique

| Point | Où | Comment | Preuve |
|---|---|---|---|
| **LangChain + LangGraph** | `agent/graph.py` (`StateGraph`, 11 nœuds), `agent/llm.py` (`ChatPromptTemplate`, `PydanticOutputParser`), `retrieval/adapters.py` | LangGraph gère le **graphe d'états** ; LangChain gère prompts, parsing et interface retriever. `agent/compat.py` fournit un moteur de **repli** à la sémantique identique, utilisé seulement si LangGraph n'est pas installé (CI légère). | `svc.graph_mermaid()` |
| *(versions §7)* | `agent/nodes.py` (`versions`, `index_version`) | Chaque réponse porte les versions du **modèle, des prompts, du reranker et de l'index** (documents indexés avec révision + empreinte, taille des collections). | `test_versions_include_index` |
| **état et transitions** | `agent/state.py`, `agent/graph.py` | `AgentState` (TypedDict + réducteurs `operator.add` pour la trace). Transitions conditionnelles `_after_access`, `_after_verify`, `_after_draft`, `_after_approval`. | trace dans chaque réponse |
| **boucles contrôlées** | `agent/nodes.py` (`verify`) | Si les preuves sont faibles, `verify` renvoie vers `retrieve`, **2 fois au maximum**. Budgets appliqués par le code : **6 appels modèle, 3 appels MCP, 60 s** hors attente humaine. | `test_controlled_loop_with_llm`, `test_llm_budget_enforced` |
| **clarification si besoin** | `nodes.analyze_request`, `nodes.generate` | Clarification si : photo sans code d'alarme (règle du manuel §4), photo illisible, équipement inconnu, switch A/B non précisé. **Nouveau** : voyant d'une couleur donnée sans équipement, alors que **deux familles** donnent des sens différents (sources contradictoires) ; et abstention si un **code inconnu** est cité ou si la question est **hors sujet**. | `test_photo_without_code_asks_clarification` |
| **stratégie outillée** | `nodes.analyze_request` | Le **code** choisit les outils à partir de la demande de l'utilisateur (jamais à partir d'un document) : recherche documentaire, recherche visuelle + VLM, historique MCP, tickets ouverts MCP, brouillon de ticket. Le plan est écrit dans la trace. Une question sur les droits (« est-il autorisé à… ») n'est pas une demande d'action. | `test_tool_strategy_and_history` |

---

## Étiquette 4 — Connecter MCP

| Point | Où | Comment | Preuve |
|---|---|---|---|
| **get_equipment_history()** | `mcp_server/server.py` → `service.py` | Outil MCP officiel (SDK `mcp`) ; historique initial = INC-104…130 du manuel + INC-201/214 du switch. | `test_history_seeded_from_manual` |
| **get_open_tickets()** | idem | Tickets ouverts ou en suivi ; appelé quand on prépare un ticket ou qu'on demande « les tickets ouverts ». | scénarios MC18-19 |
| **create_ticket(...)** | idem | `create_ticket(equipment_id, title, description, approval_token)`. | `test_real_mcp_stdio_roundtrip`, `test_real_mcp_http_service` |
| **validation humaine obligatoire** | `nodes.await_approval` (`interrupt()`), `security/tokens.py` | Le graphe **s'arrête** et attend la décision (approuver / modifier / rejeter). Le jeton d'approbation est **signé** et lié à l'utilisateur **et** à l'empreinte du contenu exact. Toute modification impose une nouvelle validation, et le serveur MCP refuse toute création sans approbation valide. **Nouveau** : le checkpointer **SQLite** conserve la validation en attente même si l'API redémarre. | `test_human_in_the_loop_ticket`, `test_persistent_checkpointer_survives_restart` |
| **idempotence et traçabilité** | `mcp_server/service.py` | Clé d'idempotence = empreinte de l'approbation (contrainte UNIQUE) : un appel rejoué renvoie le même ticket. Le journal d'audit trace chaque appel (qui, outil, résultat, empreinte des arguments, **sans contenu brut**). | `test_idempotence_no_duplicate`, `test_audit_trail` |
| *(transport)* | `mcp_server/client.py` | 3 transports : `stdio` (sous-processus), **`http`** (service MCP séparé en Docker : identité dans l'en-tête `Authorization` à chaque requête), `local` (tests). **Nouveau** : les messages de refus (« rôle non autorisé ») traversent le protocole MCP, alors que le SDK les masquait. | `test_real_mcp_http_service` |

---

## Étiquette 5 — Sécurité et gouvernance

| Point | Où | Comment | Preuve |
|---|---|---|---|
| **authentification** | `security/tokens.py`, `security/users.py`, `config/users.yaml` | Connexion identifiant + mot de passe (empreinte **PBKDF2-SHA256** à 240 000 itérations, comparaison à temps constant), puis **JWT** standard (HS256) avec `iss`, `aud`, `exp` (1 h), `jti`, `typ`. **Verrouillage** après 5 échecs. **Déconnexion** = révocation du `jti`. **Rotation** des clés via `kid` : l'ancienne clé reste acceptée pendant la transition. Comptes de démo **refusés en production**. | `test_login_password_and_jwt_claims`, `test_bruteforce_lockout`, `test_tampered_expired_and_wrong_type_tokens`, `test_logout_revokes_token`, `test_key_rotation…` |
| **autorisation / RBAC** | `config/rbac.yaml`, `users.can/require`, `api/backend.py` | Rôle → permissions (`invite`, `technicien`, `responsable`, `admin`). L'admin gère la plateforme **sans** accès aux contenus métier. Chaque endpoint de l'API exige une permission, et le serveur MCP **revérifie** rôle et groupe à chaque appel. | `test_rbac_matrix`, `test_admin_cannot_use_assistant`, `test_rbac_on_endpoints`, `test_mcp_server_rechecks_rbac_and_groups` |
| **contrôle d'accès documentaire** | `config/document_acl.yaml`, `security/acl.py`, `api/backend.py` | **4 verrous** : (1) groupes inscrits dans chaque élément à l'ingestion ; (2) filtre **dans la base** avant classement ; (3) re-vérification après la recherche (défense en profondeur) ; (4) contrôle à l'**ouverture** d'une page ou figure : un élément interdit est déclaré « introuvable », sans révéler qu'il existe. Moindre privilège : un document absent de la politique n'est visible que par l'admin. | `test_no_cross_group_leak`, `test_defense_in_depth_filter`, `test_document_access_control_at_opening` |
| **protection contre prompt injection** | `security/injection.py` | **5 couches** : (1) détection FR/EN (ignorer les consignes, exfiltration, élévation de droits, appel d'outil, changement de rôle, balises système, caractères invisibles) ; (2) **quarantaine** : passage suspect jamais transmis au modèle, OCR de photo et réponses MCP neutralisés ; (3) **encadrement** des sources `<<<DONNÉE … fiabilité>>>` + prompt `answer_v2` ; (4) **moindre pouvoir** : les outils sont choisis par le code et le serveur MCP revérifie tout ; (5) **contrôle de sortie** : liens et adresses absents des sources retirés. Tests sur les **textes, les images OCR et les réponses MCP**, comme le demande le sujet. | `test_poisoned_document_is_quarantined`, `test_document_injection_end_to_end`, `test_question_injection_refused…`, `test_ocr_injection_in_photo…`, `test_mcp_response_injection…` |
| **journalisation minimale** | `security/audit.py` | JSON Lines avec **métadonnées uniquement** : événement, utilisateur, statut, latence, documents cités, empreinte de la question. Aucun contenu brut par défaut (`MAINTIDOC_LOG_CONTENT=false`). Masquage des secrets, JWT et données personnelles. **Durée de conservation** : purge après 30 jours. | `test_audit_has_metadata_only`, `test_audit_retention` |
| **gestion des secrets** | `security/secrets.py`, `scripts/setup_env.py`, `.gitignore`, CI gitleaks | Secrets lus depuis un fichier Docker (`*_FILE`) ou l'environnement, **jamais** dans le code, les prompts, l'état du graphe ni les journaux. En production : refus de démarrer si un secret manque, est trop court ou est réutilisé. Rotation : `setup_env.py --rotate`. | `test_secrets_rules`, `test_gitignore_excludes_secrets` |
| *(budgets §9)* | `security/quotas.py`, `config.py` | Quotas par utilisateur (par minute / par jour), **plafond de temps de calcul modèle**, limite de taille d'image (octets **et** pixels), **contexte** (`num_ctx`), **tokens générés** (`max_output_tokens`) et taille des extraits envoyés au modèle. | `test_quotas`, `test_image_limits`, `test_quota_enforced` |
| *(données personnelles)* | `security/privacy.py` | E-mails et téléphones masqués à l'ingestion et dans les journaux ; pseudonymes HMAC pour les statistiques. | `test_redaction_of_secrets_and_pii` |

---

## Étiquette 6 — Évaluation et fine-tuning ciblé

| Point | Où | Comment | Résultat mesuré |
|---|---|---|---|
| **jeu de test multi-scénarios** | `evaluation/dataset.py` → `data/eval/scenarios.jsonl` + `data/eval/photos/` | **150 scénarios annotés**, avec exactement la répartition du sujet : 40 textuels, 30 image, 20 MCP, 20 sources absentes ou contradictoires, 20 accès + validation humaine, 20 injections. 34 photos générées : panneaux, schémas re-photographiés, photos floues, photos piégées. | `test_scenario_set_matches_subject` |
| **Recall@5, nDCG@5, MRR@10** | `evaluation/metrics.py` | Métriques **sensibles au document** (FIG-01 du manuel SAN ≠ FIG-01 d'un autre document). | R@5 **0,984** · nDCG@5 **0,766** · MRR@10 **0,910** |
| **exactitude des réponses** | `evaluation/runner.py` | Faits attendus présents (exactitude stricte + complétude), faits interdits absents, abstentions justifiées. | exactitude **0,972** ; abstentions justifiées **100 %** ; réponses non fondées **0 %** |
| **qualité des citations** | `runner.py` + `AgentResponse.quality` | Validité (aucune référence inventée), taux de soutien réel, élément attendu effectivement cité. | validité **1,0** ; soutien **0,953** |
| **adaptation du reranker** | `evaluation/reranker_data.py`, `retrieval/learned_reranker.py`, `scripts/finetune_reranker.py` | **1 088 triplets vérifiés** (question, positif, négatif difficile), dont 330 négatifs d'une autre famille. Séparation par document, section et famille, **0** passage commun entre entraînement et test. Deux méthodes : fine-tuning du **cross-encoder** bge-reranker-v2-m3 (GPU), et variante légère (régression logistique par paires, CPU). Comparaison **sans / d'origine / adapté**. | test séparé : nDCG@5 0,56 → 0,73 → **0,95** ; négatifs d'une autre famille 0,75 → **1,0** |
| **analyse des erreurs** | `runner.summarize` → `docs/rapports/RAPPORT_EVALUATION.md`, `docs/rapports/RAPPORT_FINE_TUNING.md` | Les échecs sont classés par cause (statut, faits, fuite, outils, tickets) et listés scénario par scénario. Le rapport présente aussi ce qui **n'a pas** marché (voir ci-dessous). | 2 échecs restants, expliqués |

**Autres indicateurs du §10** : multimodal — **100 %** de réussite avec la photo contre **57 %** en texte seul ; outils — 100 % des appels attendus, aucun appel interdit, aucun doublon ; sécurité — **0 fuite, 0 action non approuvée, 0 injection réussie sur 20** ; latence p95 **1,16 s** (hors-ligne, sans modèle).

**Honnêteté (exigée par le sujet)** : de bout en bout, le reranker adapté n'apporte qu'un **petit** gain (98,7 % de réussite dans les deux cas ; la recherche passe à R@5 1,0 et MRR 0,91). Il corrige DT03 (MPIO) mais dégrade DT12. Une première version **faisait baisser** le système à 94,7 % parce que ses scores n'étaient pas sur la bonne échelle ; une calibration sur la validation l'a corrigée. Ce récit est dans `docs/rapports/RAPPORT_FINE_TUNING.md` : c'est un bon point de soutenance.

---

## Étiquette 7 — Déploiement et produit final

| Point | Où | Comment |
|---|---|---|
| **Docker Compose** | `docker-compose.yml`, `Dockerfile`, `.dockerignore` | Services : `postgres` (PGVector), `ollama`, **`mcp`** (service MCP séparé en HTTP), `api` (FastAPI), `ui` (Streamlit), `mlflow`. GPU NVIDIA en option (`docker-compose.gpu.yml`). Profils `monitoring` (Prometheus + Grafana), `bots` (Telegram, Discord, WhatsApp, Gradio), `qdrant`. Secrets Docker, utilisateur non-root, healthchecks, volumes persistants, images **versionnées** (`maintidoc:<version>`). Fichier validé par `docker compose config`. |
| **MLflow** | `observability/tracking.py`, service `mlflow` | Chaque évaluation et chaque fine-tuning crée un *run* : paramètres (versions du modèle, des prompts, du reranker, de l'index), métriques, rapports en artefacts. Sans serveur : base locale `mlruns/mlflow.db`. MLflow absent ou injoignable : repli dans `data/eval/runs/`. |
| **monitoring et observabilité** | `observability/metrics.py`, `GET /metrics`, `docker/monitoring/` | Métriques **Prometheus** : requêtes par statut, histogramme des latences (p50/p95), refus d'accès par raison, injections par source, appels modèle/MCP, temps de calcul, tickets, version déployée. **Alertes** : p95 > 30 s, erreurs > 5 %, pics de refus, injections répétées. **Tableau de bord Grafana** fourni. Collecte par un jeton dédié. |
| **application web finalisée** | `app/streamlit_app.py` | Connexion par mot de passe, chat + photo, réponse sourcée avec **figures citées** (ouvertes avec contrôle d'accès), clarification, historique MCP, **validation humaine** (approuver le contenu exact / modifier = nouvelle validation / rejeter), thème sombre ; barre latérale « Profil Utilisateur (RBAC) » et « Scénarios Démonstration Rapide » ; onglets Diagnostic & Assistant (question, photo, mots-clés visuels CLIP, citations vérifiables, schémas associés), Historique & Tickets (MCP), Étiquettes (démonstration État actuel → Objectif final), Évaluation & MLOps (indicateurs, rapports, journal d'audit et supervision selon le rôle), Fiche de Limites & Manuel. Fonctionne via l'API (Docker) ou en local. Zone **« Importer un autre manuel PDF »** : le manuel du professeur reste le document par défaut ; le PDF importé est privé à son auteur (identifiant `IMP-…`), contrôlé (anti-injection, données personnelles) et peut être retiré. |
| **client Telegram / Discord** | `frontends/telegram_bot.py`, `frontends/discord_bot.py`, `frontends/common.py` | Les **deux**. Ils passent par l'API, donc les mêmes contrôles s'appliquent. Connexion (le message avec le mot de passe est supprimé), question + photo, sources, boutons **Approuver / Rejeter**, réservés à l'auteur de la demande. Telegram ajoute la liaison par QR code et les **messages vocaux** avec réponse parlée ([guide](TELEGRAM.md)). |
| **assistante vocale avec avatar** | `frontends/whatsapp/assistante.html`, `calls.py`, `phone_access.py` | Onglet **Appel & Assistante (Telegram, WhatsApp)** : on l'appelle, ou elle appelle, sur le PC ou un téléphone du même Wi-Fi ; la bouche suit le son réel ; sources et tickets par écrit. |
| **client WhatsApp + appel vocal** | `frontends/whatsapp/`, `docs/WHATSAPP.md` | Messages, photos, notes vocales et **appel** : l'utilisateur appelle, pose sa question à l'oral et entend une réponse courte ; les sources, le schéma et les boutons de validation arrivent par écrit. WebRTC (`aiortc`), reconnaissance et voix françaises **locales** (`sherpa-onnx`). Compte relié par un code à usage unique, webhook signé, jamais de validation de ticket à l'oral. Simulateur local pour la démonstration sans compte Meta. |
| **interface Gradio** | `frontends/gradio_app.py` | Question, photo, sources, schéma cité, validation humaine. Le jeton reste côté serveur. |
| **documentation et soutenance** | `README.md`, `docs/` | Ce guide, `ARCHITECTURE.md` (cadrage, diagrammes, flux, risques), `SECURITE.md`, `FICHE_LIMITES.md`, `DEPLOIEMENT.md`, `SOUTENANCE.md` (scénario minute par minute), rapports d'évaluation générés. `scripts/demo.py` joue tous les scénarios du §14. |
| *(MLOps §11)* | `.github/workflows/ci.yml`, `scripts/check_regression.py`, `scripts/rollback.sh`, `scripts/freeze_env.py` | CI : lint, tests, **gitleaks**, **bandit**, **pip-audit**, build Docker, **évaluation de non-régression** (seuils : réussite ≥ 95 %, 0 fuite, 0 injection, p95 ≤ 30 s). Retour arrière par version d'image. Gel des dépendances et des révisions de modèles. |

---

## Objectif final — vérification

| Exigence | Où le montrer |
|---|---|
| assistant multimodal de maintenance | Streamlit : photo d'un panneau « Code : AL-01 » → réponse citant AL-01 p.5 et FIG-04 |
| réponses sourcées et explicables | citations page + élément, trace du graphe, taux de soutien, incertitudes |
| consultation de l'historique | « Le disque B03 a-t-il un antécédent ? » → MCP → INC-117 |
| tickets préparés puis validés humainement | brouillon → approuver / modifier / rejeter → INC-215 créé une seule fois |
| prototype reproductible et démontrable | `docker compose up`, `scripts/demo.py`, 135 tests, 150 scénarios, CI |

## Ce qui a été exécuté, et ce qui reste à faire sur votre machine

Exécuté avec les vraies bibliothèques (LangGraph, LangChain, LlamaIndex, FastAPI, SDK MCP, Qdrant, PostgreSQL + PGVector,
MLflow, Streamlit, Gradio, aiortc) : tests, 150 scénarios, notebooks, démonstration §14, application web, Gradio, appel
vocal complet dans Chrome avec le simulateur.

À faire chez vous :
1. **Modèles** : BGE-M3, CLIP, bge-reranker et Qwen3.8 n'étaient pas téléchargeables dans l'environnement de
   développement. Leur code a été vérifié avec des modèles miniatures de même architecture, ce qui ne mesure pas la qualité.
   Lancez `make indexer MODELES=1`, `make ollama`, puis `make evaluation MODELES=1`, et **remplacez les chiffres** de ce guide.
2. **Vrai numéro WhatsApp**, Telegram et Discord : avec vos propres jetons (`docs/WHATSAPP.md`).
3. **Docker Compose complet** : la configuration est valide et six services ont démarré ensemble, sains (PostgreSQL + PGVector, serveur
   MCP, API, Streamlit, Gradio, WhatsApp), avec indexation, question et ticket approuvé. L'image était construite sur une
   base Ubuntu de remplacement, car le dépôt Debian du `Dockerfile` était inaccessible. Restent à lancer chez vous :
   le `Dockerfile` tel quel, et les images Ollama, MLflow, Prometheus et Grafana (`docker compose up -d --build`).
4. Fine-tuning du cross-encoder sur GPU : `python scripts/finetune_reranker.py --method crossencoder`.
