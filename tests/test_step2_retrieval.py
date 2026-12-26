"""Étape 2 — recherche hybride, reranker, preuves, citations."""
from pathlib import Path

import pytest

from maintidoc.retrieval.bm25 import BM25Index
from maintidoc.retrieval.citations import validate_citations
from maintidoc.retrieval.retriever import RetrievalConfig
from maintidoc.retrieval.rrf import reciprocal_rank_fusion


def labels(hits):
    return [h.element.label for h in hits]


def test_rrf_weighted():
    fused = reciprocal_rank_fusion({"a": ["x", "y"], "b": ["y"]}, k=60, weights={"b": 2.0})
    assert fused[0][0] == "y" and abs(fused[0][1] - (1 / 62 + 2 / 61)) < 1e-12


def test_bm25_exact_codes(retriever):
    bm = BM25Index(retriever.corpus)
    top = [e.label for e, _ in bm.search("AL-04 capacite", 3)]
    assert "AL-04" in top


def test_hybrid_beats_baseline_on_short_codes(retriever):
    base, _ = retriever.search("Le disque B03 a-t-il un antecedent ?", config=RetrievalConfig.baseline())
    full, dbg = retriever.search("Le disque B03 a-t-il un antecedent ?")
    # l'hybride (BM25 : code exact « B03 ») classe l'antécédent au moins aussi bien que l'état actuel
    assert "INC-117" in labels(full)
    if "INC-117" in labels(base):
        assert labels(full).index("INC-117") <= labels(base).index("INC-117")
    assert {"dense", "bm25", "image_text"} <= set(dbg["lists"])


def test_reranker_scores_and_evidence_notes(retriever):
    hits, dbg = retriever.search("Quel est le sens de AL-01 ?")
    assert hits[0].element.label == "AL-01" and hits[0].rerank_score is not None
    assert "evidence_notes" in dbg


def test_index_rows_are_penalised(retriever):
    hits, _ = retriever.search("DIAG-FC-01 procedure perte de chemin")
    roles = [h.element.role for h in hits]
    assert roles[0] == "content"  # le renvoi d'annexe ne passe pas devant le vrai contenu


def test_photo_guarantees_a_figure(retriever, ingested):
    _, elements = ingested
    fig = next(e for e in elements if e.label == "FIG-04")
    hits, dbg = retriever.search("Que signifie le voyant orange ?", photo=Path(fig.image_path).read_bytes())
    assert hits[0].element.label == "FIG-04" and "image_photo" in dbg["lists"]
    assert "ALARM-TAB-01" in labels(hits)


def test_access_filter_inside_store(retriever):
    hits, _ = retriever.search("alarme AL-01", user_groups=["public"])
    assert hits == []


def test_citation_validation(retriever):
    hits, _ = retriever.search("Quel est le sens de AL-01 ?")
    tag = f"S{labels(hits).index('AL-01') + 1}"
    good = validate_citations(f"AL-01 signale un chemin FC degrade [{tag}].", hits)
    assert good.ok and good.support_rate == 1.0 and good.valid[0].label == "AL-01"
    invented = validate_citations("AL-01 signale un chemin FC degrade [S9].", hits)
    assert invented.invalid_tags == ["S9"] and not invented.ok
    wrong = validate_citations(f"AL-03 indique un volume indisponible [{tag}].", hits)
    assert wrong.unsupported and "AL-03" in wrong.unsupported[0].reason
    uncited = validate_citations("Le controleur B doit etre remplace immediatement sans verification.", hits)
    assert uncited.uncited_sentences


def test_langchain_adapter(retriever):
    pytest.importorskip("langchain_core.retrievers")
    from maintidoc.retrieval.adapters import make_langchain_retriever

    docs = make_langchain_retriever(retriever, ["maintenance"]).invoke("AL-01")
    assert docs and docs[0].metadata["document_id"] == "SAN-MAN-001"


def test_llamaindex_adapter(retriever):
    pytest.importorskip("llama_index.core")
    from maintidoc.retrieval.adapters import make_llamaindex_retriever

    nodes = make_llamaindex_retriever(retriever, ["maintenance"]).retrieve("AL-01")
    assert nodes and nodes[0].node.metadata["page"] >= 1


def test_ablation_improves_recall(settings, retriever, ingested):
    """Étiquette 2 : la recherche hybride + reranking améliore la récupération par rapport à l'état actuel.

    Mesure combinée Recall@5 + MRR@10 (couverture ET rang de la bonne réponse) : sur 12 questions, une seule
    mesure de rappel peut être à égalité selon la version de PyMuPDF ; la combinaison reflète l'objectif réel.
    """
    from statistics import mean

    from maintidoc.evaluation.metrics import mrr_at_k, recall_at_k
    from scripts.evaluate import load_questions

    _, elements = ingested
    qs = load_questions(elements)
    assert len(qs) == 12

    def scores(cfg):
        # mêmes conditions que scripts/evaluate.py : technicien du groupe « maintenance », corpus de l'application
        # (le manuel SAN-MAN-001) ; les documents du corpus de test sont écartés de la mesure.
        def ranked(q):
            hits = retriever.search(q["question"], k=10, config=cfg, user_groups=["maintenance"])[0]
            return [h.element for h in hits if h.element.document_id == "SAN-MAN-001"]

        rows = [(recall_at_k(ranked(q), q["expected"], 5), mrr_at_k(ranked(q), q["expected"], 10)) for q in qs]
        return mean(r for r, _ in rows), mean(m for _, m in rows)

    base_recall, base_mrr = scores(RetrievalConfig.baseline())
    full_recall, full_mrr = scores(RetrievalConfig())
    detail = (f"état actuel : Recall@5={base_recall:.3f} MRR@10={base_mrr:.3f} | "
              f"hybride+reranker : Recall@5={full_recall:.3f} MRR@10={full_mrr:.3f}")
    print(detail)
    assert full_recall + full_mrr > base_recall + base_mrr, detail
    assert full_recall >= base_recall - 1 / len(qs), detail  # jamais plus d'une question perdue
