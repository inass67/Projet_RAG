"""Points du sujet ajoutés après l'audit de conformité :
fichiers originaux archivés, §7 versions (modèle, prompt, reranker, INDEX), §9 limites contexte / tokens générés."""
import pytest

from maintidoc.stores.file_store import LocalFileStore, figure_key, restore_image, source_key


def test_local_file_store_roundtrip_and_traversal(tmp_path):
    store = LocalFileStore(tmp_path / "files")
    f = tmp_path / "a.png"
    f.write_bytes(b"\x89PNG-test")
    key = figure_key("SAN-MAN-001", "1.1", str(f))
    assert store.put(key, f) == "local://SAN-MAN-001/1.1/figures/a.png"
    assert store.exists(key) and store.get(key) == b"\x89PNG-test"
    with pytest.raises(ValueError):
        store.get("../../etc/passwd")  # aucune clé ne sort du dossier
    assert source_key("SAN-MAN-001", "1.1", "C:/x/manuel.pdf") == "SAN-MAN-001/1.1/source/manuel.pdf"


def test_sync_archives_pdf_and_figures(settings, synced):
    """L'indexation archive le PDF original et les images des figures (versionnées par révision)."""
    from maintidoc.ingestion.pipeline import load_all_elements
    from maintidoc.stores.file_store import create_file_store

    store = create_file_store(settings)
    _, elements = load_all_elements(settings.processed_dir)
    fig = next(e for e in elements if e.document_id == "SAN-MAN-001" and e.label == "FIG-04")
    assert store.exists(source_key("SAN-MAN-001", fig.revision, fig.source_file))
    assert store.exists(figure_key(fig.document_id, fig.revision, fig.image_path))
    # l'image reste disponible même si le cache local disparaît
    cached = fig.model_copy(update={"image_path": fig.image_path + ".absent"})
    store.put(figure_key(cached.document_id, cached.revision, cached.image_path), __import__("pathlib").Path(fig.image_path))
    assert restore_image(store, cached)[:4] == b"\x89PNG"


def test_versions_include_index(agent, tokens):
    r = agent.ask(tokens["tech.amine"], "Que signifie l'alarme AL-01 ?")
    v = r.versions
    for key in ("model", "prompts", "reranker", "index"):
        assert key in v, key
    assert "text=" in v["index"] and "image=" in v["index"]


def test_generation_limits_sent_to_ollama(monkeypatch, settings):
    from maintidoc.generation.ollama_client import OllamaClient

    sent = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"message": {"content": "{}"}}

    def fake_post(url, json, timeout):
        sent.update(json)
        return Resp()

    monkeypatch.setattr("maintidoc.generation.ollama_client.requests.post", fake_post)
    OllamaClient("http://x", "qwen3.8:27b").chat("s", "u", num_ctx=settings.num_ctx, num_predict=settings.max_output_tokens)
    assert sent["options"]["num_ctx"] == settings.num_ctx
    assert sent["options"]["num_predict"] == settings.max_output_tokens
