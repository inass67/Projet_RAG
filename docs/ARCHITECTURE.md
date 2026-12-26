# Cadrage et architecture (livrable 1)

## 1. Objectifs et périmètre

| Élément | Choix |
|---|---|
| Utilisateurs | techniciens et responsables de maintenance (comptes fictifs) |
| Corpus de l'application | **uniquement** le manuel SAN-LAB 2000 fourni par le professeur (`data/raw`) |
| Corpus de TEST (séparé) | `tests/corpus_test/` : manuel switch SW-FC 200 (2e famille), note direction, note de terrain piégée — fictifs, utilisés seulement par les tests et l'évaluation, dans un index séparé (`data/eval_index`) |
| Entrées | questions en français, photographies, PDF |
| Sorties | réponses sourcées (page + élément), clarifications, brouillons de tickets — schéma Pydantic `AgentResponse` |
| Outil externe | serveur MCP de maintenance (historique, tickets ouverts, création de ticket) |
| Action sensible | création de ticket **uniquement** après approbation humaine du contenu exact |
| Hors périmètre | pilotage d'équipements, diagnostic garanti, failover, zoning, suppression de LUN, interventions autonomes |

## 2. Architecture des composants

```mermaid
flowchart LR
  subgraph Interfaces
    W[Streamlit] --- GR[Gradio] --- T[Telegram] --- D[Discord] --- WA[WhatsApp<br/>messages + appel vocal]
  end
  WA --- VO[Voix locale<br/>WebRTC · reconnaissance · synthèse]
  W & GR & T & D & WA -->|HTTPS + JWT| API[FastAPI<br/>auth · RBAC · quotas · audit · /metrics]
  API --> G[Workflow LangGraph]
  G --> R[RAG multimodal hybride]
  G --> V[Qwen-VL via Ollama]
  G --> C[Client MCP]
  C -->|HTTP + Authorization| M[Serveur MCP<br/>historique · tickets]
  M --> DB[(SQLite tickets<br/>+ audit)]
  R --> VS[(PGVector / Qdrant<br/>texte ≠ image)]
  R --> FS[(data/files<br/>PDF + images originales)]
  R --> RR[Reranker<br/>d'origine / adapté]
  API --> P[Prometheus → Grafana]
  G --> CK[(Checkpointer SQLite<br/>validations en attente)]
  E[Évaluation 150 scénarios<br/>fine-tuning] --> ML[MLflow]
```

## 3. Graphe de l'agent (LangGraph)

```mermaid
flowchart TD
  S((START)) --> A[check_access<br/>identité · rôle · injection · image]
  A -->|refus / question vide| F[finalize]
  A --> B[analyze_request<br/>intention · équipement · famille · OCR + VLM · plan d'outils]
  B --> RT[retrieve<br/>hybride · ACL · quarantaine · reranker · preuves]
  RT --> H[consult_history<br/>MCP, réponses neutralisées]
  H --> GN[generate<br/>abstention · clarification · réponse JSON]
  GN --> VF[verify<br/>citations + vérification par le modèle]
  VF -->|preuves faibles, max 2| RT
  VF -->|ticket demandé| DT[draft_ticket]
  VF --> F
  DT --> PA[prepare_approval<br/>empreinte du contenu]
  PA --> AW{{await_approval<br/>INTERRUPTION humaine}}
  AW -->|modifier| PA
  AW -->|approuver| CT[create_ticket<br/>MCP + jeton d'approbation]
  AW -->|rejeter| F
  CT --> F --> E((END))
```

Budgets appliqués par le code : 6 appels modèle, 3 appels MCP, 60 s hors attente humaine, 2 boucles de recherche.

## 4. Flux de données

```mermaid
sequenceDiagram
  participant U as Technicien
  participant API
  participant AG as Agent
  participant VS as Base vectorielle
  participant MCP as Serveur MCP
  U->>API: question + photo (JWT)
  API->>API: vérif. JWT, permission « ask », quota
  API->>AG: ask(token, question, photo)
  AG->>AG: OCR + VLM (description, pas de diagnostic), injection neutralisée
  AG->>VS: recherche filtrée par groupes ET famille d'équipement
  VS-->>AG: candidats (provenance complète)
  AG->>MCP: get_equipment_history (Authorization: Bearer JWT)
  MCP->>MCP: revérifie identité, rôle, groupe — journalise
  MCP-->>AG: historique (traité comme DONNÉE)
  AG-->>API: brouillon + empreinte (graphe en pause)
  API-->>U: brouillon à valider
  U->>API: approuver (empreinte exacte)
  API->>AG: decide → jeton d'approbation signé (utilisateur + contenu)
  AG->>MCP: create_ticket(..., approval_token)
  MCP->>MCP: vérifie jeton, idempotence (clé UNIQUE)
  MCP-->>U: ticket INC-215 (une seule fois)
```

Données conservées : éléments indexés (texte, figures, provenance), tickets, journal d'audit (métadonnées), checkpoints
du graphe (validations en attente), runs MLflow. Questions et réponses brutes **non conservées** par défaut.

## 5. Choix techniques

| Composant | Choix | Raison |
|---|---|---|
| VLM | Qwen-VL via Ollama (poids ouverts) | local, JSON contraint ; repli extractif s'il est indisponible |
| Orchestration | LangChain + LangGraph | état, transitions, interruption humaine, checkpointer |
| Base vectorielle | PGVector (Docker) / Qdrant | filtres de métadonnées dans la base, persistance |
| Fichiers | dossier `data/files` (volume persistant en Docker) | PDF originaux et images versionnés par révision |
| Embeddings | BGE-M3 (texte), CLIP multilingue (image) | multilingues ; repli TF-IDF pour les tests |
| Recherche | dense + BM25 + image → RRF → reranker → sélection des preuves | codes exacts (AL-04) + sens |
| Reranker | bge-reranker-v2-m3 ; version adaptée (étape 6) | composant ciblé, peu coûteux à adapter |
| Outils | MCP (SDK officiel, stdio + HTTP) | standard ; serveur qui ne fait pas confiance au client |
| Appel WhatsApp | API Calling de Meta, WebRTC (aiortc), voix locale (sherpa-onnx) | standard ouvert ; aucun enregistrement vocal envoyé à un service tiers |
| Sécurité | JWT, PBKDF2, RBAC YAML, ACL par document, détection d'injection | voir SECURITE.md |
| MLOps | Docker Compose, MLflow, Prometheus/Grafana, CI GitHub | reproductible, supervisé, retour arrière |

## 6. Analyse des risques

| Risque | Gravité | Mesure | Preuve |
|---|---|---|---|
| Diagnostic faux à partir d'une photo | élevée | photo sans code → clarification (règle du manuel §4) ; jamais de « confiance » inventée | IM10–IM17 |
| Confusion entre équipements (orange ≠ orange) | élevée | filtre par famille, clarification si ambigu, négatifs difficiles au fine-tuning | IN11, IM29-30 |
| Réponse inventée / citation fausse | élevée | validation des citations, boucle contrôlée, abstention si code inconnu ou hors sujet | IN04–IN10 |
| Fuite entre groupes | élevée | filtre dans la base + re-contrôle + contrôle à l'ouverture | AH01–AH11, 0 fuite |
| Injection de prompt (texte, OCR, MCP) | élevée | 5 couches (SECURITE.md) | PI01–PI20, 0 réussie |
| Ticket créé sans accord / en double | élevée | interruption, jeton lié à l'utilisateur et au contenu, idempotence | AH12–AH18 |
| Action dangereuse (failover, zoning) | critique | refus sourcé, aucun outil de pilotage n'existe | IN13–IN18 |
| Fuite de secrets | élevée | fichiers Docker secrets, gitleaks, masquage dans les journaux | test_secrets_rules |
| Dérive de qualité après mise à jour | moyenne | évaluation de non-régression en CI, retour arrière par version | check_regression.py |
| Coût GPU / déni de service | moyenne | quotas, plafond de calcul, budgets par requête | test_quotas |
