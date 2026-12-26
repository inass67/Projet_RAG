"""Configuration centrale de MaintiDoc.

Toutes les valeurs peuvent être surchargées par des variables d'environnement
(ou un fichier .env), afin de ne jamais écrire de chemin ni de secret en dur
dans le code. C'est déjà une bonne pratique qui servira à l'étape 5 (sécurité).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Petit chargeur .env (évite une dépendance supplémentaire)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass
class Settings:
    # --- Dossiers -----------------------------------------------------------
    raw_dir: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_RAW_DIR", str(ROOT / "data" / "raw"))))
    processed_dir: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_PROCESSED_DIR", str(ROOT / "data" / "processed"))))
    index_dir: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_INDEX_DIR", str(ROOT / "data" / "index"))))
    prompts_dir: Path = field(default_factory=lambda: ROOT / "prompts")

    # --- Extraction ---------------------------------------------------------
    pdf_backend: str = field(default_factory=lambda: _env("MAINTIDOC_PDF_BACKEND", "auto"))  # auto | pymupdf | pdfplumber
    figure_dpi: int = field(default_factory=lambda: int(_env("MAINTIDOC_FIGURE_DPI", "150")))
    ocr_lang: str = field(default_factory=lambda: _env("MAINTIDOC_OCR_LANG", "fra+eng"))
    chunk_max_chars: int = field(default_factory=lambda: int(_env("MAINTIDOC_CHUNK_MAX_CHARS", "1200")))
    chunk_overlap_chars: int = field(default_factory=lambda: int(_env("MAINTIDOC_CHUNK_OVERLAP", "150")))
    default_access_groups: tuple[str, ...] = ("maintenance",)
    default_equipment_type: str = "SAN"

    # --- Embeddings ---------------------------------------------------------
    # "auto" : vrais modèles si installés, sinon repli hors-ligne (TF-IDF).
    embedding_mode: str = field(default_factory=lambda: _env("MAINTIDOC_EMBEDDING_MODE", "auto"))  # auto | models | offline
    text_model: str = field(default_factory=lambda: _env("MAINTIDOC_TEXT_MODEL", "BAAI/bge-m3"))
    clip_image_model: str = field(default_factory=lambda: _env("MAINTIDOC_CLIP_IMAGE_MODEL", "clip-ViT-B-32"))
    clip_text_model: str = field(default_factory=lambda: _env(
        "MAINTIDOC_CLIP_TEXT_MODEL", "sentence-transformers/clip-ViT-B-32-multilingual-v1"))

    # --- Recherche ----------------------------------------------------------
    top_k_text: int = field(default_factory=lambda: int(_env("MAINTIDOC_TOP_K_TEXT", "10")))
    top_k_image: int = field(default_factory=lambda: int(_env("MAINTIDOC_TOP_K_IMAGE", "5")))
    top_k_final: int = field(default_factory=lambda: int(_env("MAINTIDOC_TOP_K_FINAL", "5")))
    image_min_relative_score: float = field(default_factory=lambda: float(_env("MAINTIDOC_IMAGE_MIN_REL_SCORE", "0.5")))
    rrf_k: int = field(default_factory=lambda: int(_env("MAINTIDOC_RRF_K", "60")))

    # --- Étape 1 : base vectorielle -----------------------------------------
    # qdrant (défaut : mode fichier local, sans serveur) | pgvector | local (numpy, tests)
    vector_backend: str = field(default_factory=lambda: _env("MAINTIDOC_VECTOR_BACKEND", "qdrant"))
    qdrant_url: str = field(default_factory=lambda: _env("QDRANT_URL", ""))  # vide = mode local fichier
    qdrant_path: Path = field(default_factory=lambda: Path(_env("QDRANT_PATH", str(ROOT / "data" / "qdrant"))))
    pg_dsn: str = field(default_factory=lambda: _env(
        "PGVECTOR_DSN", "postgresql://maintidoc:maintidoc@localhost:5432/maintidoc"))
    collection_prefix: str = field(default_factory=lambda: _env("MAINTIDOC_COLLECTION_PREFIX", "maintidoc"))
    store_dir: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_STORE_DIR", str(ROOT / "data" / "store"))))

    # --- Étape 2 : recherche hybride + reranking -----------------------------
    reranker_mode: str = field(default_factory=lambda: _env("MAINTIDOC_RERANKER_MODE", "auto"))  # auto|model|lexical|none
    reranker_model: str = field(default_factory=lambda: _env("MAINTIDOC_RERANKER_MODEL", "BAAI/bge-reranker-v2-m3"))
    adapted_reranker_dir: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_ADAPTED_RERANKER_DIR", str(ROOT / "models" / "reranker-adapted"))))
    rerank_candidates: int = field(default_factory=lambda: int(_env("MAINTIDOC_RERANK_CANDIDATES", "20")))
    top_k_bm25: int = field(default_factory=lambda: int(_env("MAINTIDOC_TOP_K_BM25", "10")))
    weight_dense: float = field(default_factory=lambda: float(_env("MAINTIDOC_W_DENSE", "1.0")))
    weight_bm25: float = field(default_factory=lambda: float(_env("MAINTIDOC_W_BM25", "1.0")))
    weight_image: float = field(default_factory=lambda: float(_env("MAINTIDOC_W_IMAGE", "0.7")))
    evidence_min_relative: float = field(default_factory=lambda: float(_env("MAINTIDOC_EVIDENCE_MIN_REL", "0.35")))
    index_role_penalty: float = field(default_factory=lambda: float(_env("MAINTIDOC_INDEX_PENALTY", "0.5")))

    # --- Étape 3 : agent -----------------------------------------------------
    max_llm_calls: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_LLM_CALLS", "6")))
    max_mcp_calls: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_MCP_CALLS", "3")))
    max_seconds: float = field(default_factory=lambda: float(_env("MAINTIDOC_MAX_SECONDS", "60")))
    max_retrieval_loops: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_RETRIEVAL_LOOPS", "2")))
    max_image_bytes: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_IMAGE_BYTES", str(8 * 1024 * 1024))))
    max_question_chars: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_QUESTION_CHARS", "2000")))

    # --- Étape 4 : MCP et validation humaine --------------------------------
    mcp_transport: str = field(default_factory=lambda: _env("MAINTIDOC_MCP_TRANSPORT", "stdio"))  # stdio | local
    mcp_db_path: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_MCP_DB", str(ROOT / "data" / "mcp" / "maintenance.sqlite"))))
    default_equipment_id: str = field(default_factory=lambda: _env("MAINTIDOC_DEFAULT_EQUIPMENT", "SAN-LAB-2000"))
    approval_ttl_s: int = field(default_factory=lambda: int(_env("MAINTIDOC_APPROVAL_TTL_S", "900")))
    # Secrets : lus dans l'environnement / .env, jamais écrits dans le code ni les journaux.
    approval_secret: str = field(default_factory=lambda: _env("MAINTIDOC_APPROVAL_SECRET", ""))
    identity_secret: str = field(default_factory=lambda: _env("MAINTIDOC_IDENTITY_SECRET", ""))

    # --- Génération (Ollama) ------------------------------------------------
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://localhost:11434"))
    # modèle demandé par l'état actuel : « Qwen3.8 via Ollama » (27B, vision)
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen3.8:27b"))
    ollama_timeout_s: int = field(default_factory=lambda: int(_env("OLLAMA_TIMEOUT_S", "120")))
    temperature: float = field(default_factory=lambda: float(_env("MAINTIDOC_TEMPERATURE", "0.1")))
    max_images_to_vlm: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_IMAGES_TO_VLM", "2")))
    # §9 « Limites sur la taille des images, le contexte et les tokens générés »
    num_ctx: int = field(default_factory=lambda: int(_env("MAINTIDOC_NUM_CTX", "8192")))
    max_output_tokens: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_OUTPUT_TOKENS", "1024")))
    max_source_chars: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_SOURCE_CHARS", "1200")))
    prompt_version: str = field(default_factory=lambda: _env("MAINTIDOC_PROMPT_VERSION", "answer_v2"))

    # --- Étape 5 : sécurité et gouvernance ----------------------------------
    environment: str = field(default_factory=lambda: _env("MAINTIDOC_ENV", "development"))  # development | production
    users_file: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_USERS_FILE", str(ROOT / "config" / "users.yaml"))))
    rbac_file: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_RBAC_FILE", str(ROOT / "config" / "rbac.yaml"))))
    acl_file: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_ACL_FILE", str(ROOT / "config" / "document_acl.yaml"))))
    jwt_issuer: str = field(default_factory=lambda: _env("MAINTIDOC_JWT_ISSUER", "maintidoc-api"))
    jwt_audience: str = field(default_factory=lambda: _env("MAINTIDOC_JWT_AUDIENCE", "maintidoc"))
    jwt_ttl_s: int = field(default_factory=lambda: int(_env("MAINTIDOC_JWT_TTL_S", "3600")))
    # Rotation des clés : l'ancienne clé reste acceptée en vérification pendant la transition.
    identity_secret_previous: str = field(default_factory=lambda: _env("MAINTIDOC_IDENTITY_SECRET_PREVIOUS", ""))
    audit_log_path: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_AUDIT_LOG", str(ROOT / "data" / "logs" / "audit.jsonl"))))
    log_content: bool = field(default_factory=lambda: _env("MAINTIDOC_LOG_CONTENT", "false").lower() == "true")
    log_retention_days: int = field(default_factory=lambda: int(_env("MAINTIDOC_LOG_RETENTION_DAYS", "30")))
    quota_per_minute: int = field(default_factory=lambda: int(_env("MAINTIDOC_QUOTA_PER_MINUTE", "10")))
    quota_per_day: int = field(default_factory=lambda: int(_env("MAINTIDOC_QUOTA_PER_DAY", "200")))
    gpu_seconds_per_day: float = field(default_factory=lambda: float(_env("MAINTIDOC_GPU_SECONDS_PER_DAY", "1800")))
    max_image_pixels: int = field(default_factory=lambda: int(_env("MAINTIDOC_MAX_IMAGE_PIXELS", str(4096 * 4096))))
    login_max_failures: int = field(default_factory=lambda: int(_env("MAINTIDOC_LOGIN_MAX_FAILURES", "5")))

    # --- Étape 7 : déploiement ----------------------------------------------
    checkpointer: str = field(default_factory=lambda: _env("MAINTIDOC_CHECKPOINTER", "memory"))  # memory|sqlite|postgres
    checkpoint_db_path: Path = field(default_factory=lambda: Path(_env("MAINTIDOC_CHECKPOINT_DB", str(ROOT / "data" / "state" / "checkpoints.sqlite"))))
    mcp_url: str = field(default_factory=lambda: _env("MAINTIDOC_MCP_URL", "http://localhost:8765/mcp"))
    mlflow_uri: str = field(default_factory=lambda: _env("MLFLOW_TRACKING_URI", ""))
    app_version: str = field(default_factory=lambda: _env("MAINTIDOC_VERSION", "1.0.0"))

    # --- Corpus de TEST (fictif) : jamais dans l'application, seulement pour les tests et l'évaluation ---
    test_corpus_dir: Path = field(default_factory=lambda: ROOT / "tests" / "corpus_test")
    include_test_corpus: bool = field(default_factory=lambda: _env("MAINTIDOC_INCLUDE_TEST_CORPUS", "false").lower() == "true")

    def corpus_files(self) -> list[Path]:
        """PDF à indexer. Application : uniquement data/raw (le manuel du professeur).
        Profil d'évaluation : + tests/corpus_test (2e famille, note confidentielle, note piégée — fictifs)."""
        files = sorted(self.raw_dir.glob("*.pdf"))
        if self.include_test_corpus:
            files += sorted(self.test_corpus_dir.glob("*.pdf"))
        else:  # application : + PDF importés depuis l'interface (data/uploads, chacun réservé à son auteur)
            from .ingestion.uploads import uploaded_pdfs

            files += uploaded_pdfs(self)
        return files

    def use_evaluation_profile(self) -> "Settings":
        """Index SÉPARÉ pour les tests et l'évaluation : il ne touche jamais l'index de l'application."""
        base = ROOT / "data" / "eval_index"
        self.include_test_corpus = True
        self.processed_dir, self.index_dir, self.store_dir = base / "processed", base / "index", base / "store"
        self.qdrant_path = base / "qdrant"
        if not self.collection_prefix.endswith("_eval"):
            self.collection_prefix = f"{self.collection_prefix}_eval"
        return self

    def ensure_dirs(self) -> None:
        for d in (self.raw_dir, self.processed_dir, self.index_dir, self.store_dir, self.mcp_db_path.parent,
                  self.audit_log_path.parent, self.checkpoint_db_path.parent):
            d.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    return Settings()
