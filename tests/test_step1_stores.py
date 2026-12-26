"""Étape 1 — stockage vectoriel : upsert, filtres, provenance, mise à jour incrémentale."""
import os

import numpy as np
import pytest

from maintidoc.schemas import Element
from maintidoc.stores import SearchFilter
from maintidoc.stores.local_store import LocalStore


def _el(i, groups=("maintenance",), doc="DOC-A", text="texte", role="content"):
    e = Element(element_id=f"{doc}_{i}", document_id=doc, revision="1", page=1, element_type="text",
                text=f"{text} {i}", source_file="a.pdf", access_groups=list(groups), role=role)
    e.content_hash = e.compute_hash()
    return e


def _contract(store):
    """Contrat commun à toutes les bases (local, Qdrant, PGVector)."""
    store.create("text", 3, "emb-test")
    a, b, c = _el(1), _el(2, groups=("direction",)), _el(3, role="evaluation")
    store.upsert("text", [a, b, c], np.array([[1, 0, 0], [0.9, 0.1, 0], [1, 0, 0]], np.float32))
    assert store.info("text").count == 3 and store.info("text").embedder == "emb-test"
    # filtre par groupes d'accès DANS la base
    res = store.search("text", np.array([1, 0, 0], np.float32), 5, SearchFilter(access_groups=["maintenance"]))
    assert [e.element_id for e, _ in res] == ["DOC-A_1"]            # b exclu (groupe), c exclu (évaluation)
    # provenance complète restituée
    assert res[0][0].document_id == "DOC-A" and res[0][0].access_groups == ["maintenance"]
    # upsert = mise à jour, pas de doublon
    a2 = a.model_copy(update={"text": "modifié"})
    store.upsert("text", [a2], np.array([[1, 0, 0]], np.float32))
    assert store.info("text").count == 3
    assert store.get("text", ["DOC-A_1"])[0].text == "modifié"
    # suppression + empreintes
    store.delete("text", ["DOC-A_2"])
    assert set(store.hashes("text", "DOC-A")) == {"DOC-A_1", "DOC-A_3"}
    # changement d'encodeur => collection recréée
    assert store.ensure("text", 3, "autre-encodeur") is True and store.info("text").count == 0


def test_local_store_contract(tmp_path):
    _contract(LocalStore(tmp_path))


def test_qdrant_store_contract(tmp_path):
    pytest.importorskip("qdrant_client")
    from maintidoc.stores.qdrant_store import QdrantStore

    _contract(QdrantStore(url="", path=tmp_path / "qdrant", prefix="t1"))


@pytest.mark.skipif(not os.environ.get("PGVECTOR_TEST_DSN"), reason="PGVECTOR_TEST_DSN non défini (docker compose up -d postgres)")
def test_pgvector_store_contract():
    from maintidoc.stores.pgvector_store import PgVectorStore

    _contract(PgVectorStore(os.environ["PGVECTOR_TEST_DSN"], prefix="maintidoc_test"))


def test_separate_text_and_image_collections(synced):
    cols = synced["collections"]
    assert cols["text"]["count"] > cols["image"]["count"] == 8  # 6 figures SAN-MAN-001 + 2 SWF-MAN-002


def test_incremental_sync(settings, synced):
    from maintidoc.indexing.sync import registry_for, sync_corpus

    again = sync_corpus(settings)
    assert again["documents"]["SAN-MAN-001"]["status"] == "inchangé"     # même fichier : rien à refaire
    reg = registry_for(settings).get("SAN-MAN-001")
    assert reg["revision"] == "1.1" and reg["element_count"] == 73 and len(reg["file_hash"]) == 64
    forced = sync_corpus(settings, force=True)
    assert forced["documents"]["SAN-MAN-001"]["status"] == "indexé"


def test_stale_elements_are_deleted(settings, synced):
    """Un élément disparu du document (nouvelle révision) est supprimé de la base."""
    from maintidoc.stores import create_store

    store = create_store(settings)
    ghost = _el(99, doc="SAN-MAN-001")
    store.upsert("text", [ghost], np.zeros((1, store.info("text").dim), np.float32) + 0.01)
    assert "SAN-MAN-001_99" in store.hashes("text", "SAN-MAN-001")
    from maintidoc.indexing.sync import sync_corpus

    report = sync_corpus(settings, force=True)
    assert "SAN-MAN-001_99" not in store.hashes("text", "SAN-MAN-001")
    assert report["documents"]["SAN-MAN-001"]["status"] == "indexé"
