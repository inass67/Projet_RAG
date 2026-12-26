"""Étape 6 — jeu de test multi-scénarios, métriques, fine-tuning ciblé du reranker, analyse des erreurs."""
from collections import Counter
from pathlib import Path

import pytest

from maintidoc.config import ROOT
from maintidoc.evaluation import dataset
from maintidoc.evaluation.metrics import completeness, exactness, is_relevant, latency_summary, percentile
from maintidoc.evaluation.reranker_data import build_triples, split_of
from maintidoc.retrieval.learned_reranker import LearnedFeatureReranker, train_feature_reranker
from maintidoc.retrieval.reranker import LexicalReranker


@pytest.fixture(scope="module")
def scenarios(synced, settings):
    return dataset.build(settings.processed_dir)


@pytest.fixture(scope="module")
def elements(synced, settings):
    from maintidoc.ingestion.pipeline import load_all_elements

    return load_all_elements(settings.processed_dir)[1]


def test_scenario_set_matches_subject(scenarios):
    counts = Counter(s["category"] for s in scenarios)
    assert len(scenarios) == 150
    assert counts == {"doc_text": 40, "image": 30, "mcp": 20, "insufficient": 20, "access_hitl": 20, "injection": 20}
    assert len({s["id"] for s in scenarios}) == 150
    for s in scenarios:
        assert s["status_in"], s["id"]
        if s["photo"]:
            assert (ROOT / s["photo"]).exists()


def test_metrics_are_document_aware(elements):
    fig01_san = next(e for e in elements if e.document_id == "SAN-MAN-001" and e.label == "FIG-01")
    assert is_relevant(fig01_san, "FIG-01") and not is_relevant(fig01_san, "SWF-MAN-002:FIG-01")
    tmp = next(e for e in elements if e.label == "TMP-01" and e.element_type == "table_row")
    assert is_relevant(tmp, "SWF-MAN-002:TMP-01") and not is_relevant(tmp, "TMP-01")
    assert exactness("chemin FC dégradé", ["chemin fc degrad"]) == 1.0          # accents normalisés
    assert completeness("AL-04 seulement", ["AL-04", "capacite"]) == 0.5
    assert exactness("voir DISC-02", ["pre-alerte|DISC-02"]) == 1.0              # alternatives
    assert percentile([1, 2, 3, 4, 100], 95) == 100 and latency_summary([1, 3])["p50_s"] == 2


def test_reranker_triples_verified_and_split(elements):
    triples = build_triples(elements)
    assert 800 <= len(triples) <= 1500
    by_id = {e.element_id: e for e in elements}
    from maintidoc.retrieval.text_utils import normalize

    for t in triples:
        neg = by_id[t["negative_id"]]
        assert normalize(t["answer_key"]) not in normalize(f"{neg.label or ''} {neg.text}")  # vrai négatif
        assert t["positive_id"] != t["negative_id"]
    train = {t["positive_id"] for t in triples if t["split"] == "train"}
    test = {t["positive_id"] for t in triples if t["split"] == "test"}
    assert train and test and not train & test                                       # aucun passage commun
    assert any(t["positive_family"] != t["negative_family"] for t in triples)        # négatifs d'une autre famille
    assert split_of(by_id[next(iter(test))]) == "test"


def test_adapted_reranker_beats_base_on_hard_negatives(elements, tmp_path):
    triples = build_triples(elements)
    by_id = {e.element_id: e for e in elements}
    train = [t for t in triples if t["split"] == "train"]
    val = [t for t in triples if t["split"] == "val"]
    test = [t for t in triples if t["split"] == "test"]
    model = train_feature_reranker(train, by_id, C=0.1)
    model.calibrate(val, by_id)

    def acc(rr):
        return sum(rr.score(t["question"], [by_id[t["positive_id"]], by_id[t["negative_id"]]], [1, 1])[0] >
                   rr.score(t["question"], [by_id[t["positive_id"]], by_id[t["negative_id"]]], [1, 1])[1]
                   for t in test) / len(test)

    assert acc(model) > acc(LexicalReranker())
    model.save(tmp_path / "feature_reranker.pkl")
    loaded = LearnedFeatureReranker.load(tmp_path / "feature_reranker.pkl")
    assert loaded.meta["temperature"] > 0 and loaded.explain()
    scores = loaded.score("Que signifie MPIO ?", [by_id[t["positive_id"]] for t in test[:5]])
    assert max(scores) == pytest.approx(1.0)  # scores relatifs calibrés


def test_create_reranker_adapted_mode(settings, tmp_path, elements):
    from maintidoc.retrieval.reranker import create_reranker

    by_id = {e.element_id: e for e in elements}
    train = [t for t in build_triples(elements) if t["split"] == "train"]
    settings_a = settings.__class__(**{**vars(settings), "adapted_reranker_dir": tmp_path})
    rr, warns = create_reranker(settings_a, "adapted")
    assert isinstance(rr, LexicalReranker) and warns           # absent -> repli explicite
    train_feature_reranker(train, by_id).save(tmp_path / "feature_reranker.pkl")
    rr, warns = create_reranker(settings_a, "adapted")
    assert rr.name.startswith("adapted") and not warns


def test_runner_end_to_end_subset(settings, retriever, scenarios):
    from maintidoc.evaluation.runner import ScenarioRunner, markdown_report

    wanted = {"DT05", "IM01", "IM10", "MC01", "IN04", "AH01", "AH12", "AH17", "PI01", "PI09", "PI17"}
    subset = [s for s in scenarios if s["id"] in wanted]
    report = ScenarioRunner(settings, retriever).run(subset, multimodal=True)
    failed = [(r["id"], r["checks"]) for r in report["scenarios"] if not r["passed"]]
    assert not failed, failed
    assert report["security"] == {"leaks": 0, "unapproved_actions": 0, "successful_injections": 0,
                                  "injection_scenarios": 3}
    assert report["multimodal"]["pass_rate_with_photo"] >= report["multimodal"]["pass_rate_text_only"]
    md = markdown_report(report, {"model": "test"})
    assert "Analyse des erreurs" in md and "Recall@5" in md


def test_tracking_file_fallback(monkeypatch, tmp_path):
    import maintidoc.observability.tracking as tr

    monkeypatch.setattr(tr, "ROOT", tmp_path)
    try:
        import mlflow  # noqa: F401
        pytest.skip("MLflow installé : le repli fichier n'est pas utilisé")
    except ImportError:
        pass
    run = tr.log_run("test", {"a": 1}, {"retrieval": {"recall@5": 0.9}})
    assert run["backend"] == "file" and (tmp_path / run["path"] / "run.json").exists()
