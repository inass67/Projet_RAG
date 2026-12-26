"""Import d'un PDF depuis l'interface : le manuel du professeur reste le document par défaut,
le PDF importé n'est visible que par son auteur et ne peut jamais remplacer un document officiel."""
import shutil
from pathlib import Path

import pytest

from maintidoc.api.backend import ApiError, Backend

ROOT = Path(__file__).resolve().parent.parent
MANUEL = ROOT / "data" / "raw" / "SAN-MAN-001_Manuel_Maintenance_SAN.pdf"
AUTRE_PDF = ROOT / "tests" / "corpus_test" / "SWF-MAN-002_Manuel_Switch_FC.pdf"  # porte son propre identifiant


@pytest.fixture(scope="module")
def app_backend(tmp_path_factory):
    """Application isolée (corpus = manuel du professeur seul), dans un dossier temporaire."""
    from maintidoc.agent.service import AgentService
    from maintidoc.config import Settings
    from maintidoc.indexing.sync import sync_corpus

    base = tmp_path_factory.mktemp("app_import")
    (base / "raw").mkdir()
    shutil.copy(MANUEL, base / "raw" / MANUEL.name)
    s = Settings()
    s.raw_dir = base / "raw"
    s.processed_dir, s.index_dir, s.store_dir = base / "processed", base / "index", base / "store"
    s.qdrant_path, s.mcp_db_path = base / "qdrant", base / "mcp" / "m.sqlite"
    s.include_test_corpus = False
    s.vector_backend, s.embedding_mode, s.reranker_mode, s.mcp_transport = "local", "offline", "lexical", "local"
    s.ollama_url = "http://127.0.0.1:9"
    s.audit_log_path = base / "logs" / "audit.jsonl"
    s.quota_per_minute = 100
    sync_corpus(s)
    return Backend(s, agent=AgentService.create(s))


def _login(b, user, pwd):
    return b.login(user, pwd)["access_token"]


def test_default_manual_and_private_import(app_backend):
    b = app_backend
    assert b.health()["default_documents"] == [MANUEL.name]
    amine = _login(b, "tech.amine", "Amine-Demo-2026")
    sara = _login(b, "resp.sara", "Sara-Demo-2026")

    res = b.upload_document(amine, AUTRE_PDF.name, AUTRE_PDF.read_bytes())
    doc_id = res["document_id"]
    assert doc_id.startswith("IMP-") and doc_id != "SWF-MAN-002"  # identifiant imposé, jamais celui du PDF
    assert [d["document_id"] for d in b.my_documents(amine)] == [doc_id]
    assert b.my_documents(sara) == []

    # le PDF importé est interrogeable par son auteur…
    r = b.ask(amine, "Que signifie le code TMP-01 ?")
    assert any(c.document_id == doc_id for c in r.citations), r.answer
    # … mais invisible pour les autres utilisateurs (même avec le groupe « reseau » du vrai manuel switch)
    r = b.ask(sara, "Que signifie le code TMP-01 ?")
    assert all(c.document_id != doc_id for c in r.citations)

    # le manuel par défaut reste disponible et inchangé
    r = b.ask(amine, "Que signifie l'alarme AL-01 ?")
    assert r.status == "answered" and any(c.document_id == "SAN-MAN-001" for c in r.citations)
    official = [e for e in b.agent.retriever.store.all_elements("text") if e.document_id == "SAN-MAN-001"]
    assert official and all(e.access_groups == ["maintenance"] for e in official)
    imported = [e for e in b.agent.retriever.store.all_elements("text") if e.document_id == doc_id]
    assert imported and all(e.access_groups == ["perso:tech.amine"] and not e.trusted for e in imported)

    events = [e["event"] for e in b.audit.entries()]
    assert "upload_document" in events

    # retrait : le document disparaît de l'index
    assert b.remove_document(amine, doc_id)
    assert b.my_documents(amine) == []
    assert not [e for e in b.agent.retriever.store.all_elements("text") if e.document_id == doc_id]


def test_upload_refusals(app_backend):
    b = app_backend
    amine = _login(b, "tech.amine", "Amine-Demo-2026")
    with pytest.raises(ApiError) as e:  # pas un PDF
        b.upload_document(amine, "photo.pdf", b"\x89PNG pas un pdf")
    assert e.value.status == 400
    invite = _login(b, "invite.yanis", "Yanis-Demo-2026")
    with pytest.raises(ApiError) as e:  # rôle sans la permission upload_documents
        b.upload_document(invite, AUTRE_PDF.name, AUTRE_PDF.read_bytes())
    assert e.value.status == 403
    nadia = _login(b, "tech.nadia", "Nadia-Demo-2026")
    assert b.remove_document(nadia, "IMP-TECH-AMINE-00000000") is False  # on ne retire que ses propres PDF
