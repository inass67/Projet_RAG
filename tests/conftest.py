import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from maintidoc.config import Settings  # noqa: E402

PDF = ROOT / "data" / "raw" / "SAN-MAN-001_Manuel_Maintenance_SAN.pdf"


@pytest.fixture(scope="session")
def settings(tmp_path_factory) -> Settings:
    base = tmp_path_factory.mktemp("maintidoc")
    s = Settings()
    s.processed_dir = base / "processed"
    s.index_dir = base / "index"
    s.store_dir = base / "store"
    s.qdrant_path = base / "qdrant"
    s.mcp_db_path = base / "mcp" / "maintenance.sqlite"
    s.include_test_corpus = True     # tests : manuel du professeur + corpus de test fictif (tests/corpus_test)
    s.vector_backend = "local"
    s.embedding_mode = "offline"     # tests reproductibles, sans GPU ni téléchargement
    s.reranker_mode = "lexical"
    s.mcp_transport = "local"
    s.ollama_url = "http://127.0.0.1:9"  # port fermé : modèle « indisponible » par défaut
    s.audit_log_path = base / "logs" / "audit.jsonl"
    s.checkpoint_db_path = base / "state" / "checkpoints.sqlite"
    s.identity_secret = "secret-identite-de-test-0123456789abcdef"
    s.approval_secret = "secret-approbation-de-test-0123456789abcdef"
    s.ensure_dirs()
    return s


@pytest.fixture(scope="session")
def ingested(settings):
    from maintidoc.ingestion.pipeline import ingest_pdf

    return ingest_pdf(PDF, settings)


@pytest.fixture(scope="session")
def synced(settings, ingested):
    from maintidoc.indexing.sync import sync_corpus

    return sync_corpus(settings)


@pytest.fixture(scope="session")
def retriever(settings, synced):
    from maintidoc.retrieval.retriever import HybridRetriever

    return HybridRetriever.load(settings)


@pytest.fixture()
def maintenance(settings, tmp_path):
    from maintidoc.mcp_server.service import MaintenanceService

    return MaintenanceService(tmp_path / "m.sqlite", settings.identity_secret, settings.approval_secret)


@pytest.fixture()
def tokens(settings):
    from maintidoc.security.users import demo_token

    return {u: demo_token(settings, u) for u in ("tech.amine", "tech.nadia", "resp.sara", "invite.yanis", "admin.lina")}


@pytest.fixture()
def agent(settings, retriever, maintenance):
    from maintidoc.agent.service import AgentService

    return AgentService.create(settings, retriever=retriever, maintenance=maintenance)
