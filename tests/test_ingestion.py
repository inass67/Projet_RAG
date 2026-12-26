from pathlib import Path


def by_label(elements, label, etype=None):
    return [e for e in elements if e.label == label and (etype is None or e.element_type == etype)]


def test_document_identity(ingested):
    info, _ = ingested
    assert info.document_id == "SAN-MAN-001"
    assert info.revision == "1.1"
    assert info.page_count == 9


def test_quality_warnings(ingested):
    info, _ = ingested
    assert 8 in info.empty_pages
    assert any("contradictoires" in w for w in info.warnings)  # 1.1 vs 1.0


def test_five_figures_with_captions_and_images(ingested):
    _, elements = ingested
    for i in range(1, 6):
        figs = by_label(elements, f"FIG-0{i}", "figure")
        assert len(figs) == 1, f"FIG-0{i} manquante"
        fig = figs[0]
        assert fig.caption and fig.caption.startswith(f"FIG-0{i}")
        assert fig.image_path and Path(fig.image_path).exists()
        assert fig.page == i + 1  # FIG-01 page 2 ... FIG-05 page 6


def test_alarm_table_and_rows(ingested):
    _, elements = ingested
    table = by_label(elements, "ALARM-TAB-01", "table")
    assert table and table[0].page == 5
    for code in ("AL-00", "AL-01", "AL-02", "AL-03", "AL-04"):
        rows = by_label(elements, code, "table_row")
        assert rows, code
        assert rows[0].ref_ids[0] == "ALARM-TAB-01"
    al01 = by_label(elements, "AL-01", "table_row")[0]
    assert "Chemin FC degrade" in al01.text


def test_incident_history_rows(ingested):
    _, elements = ingested
    for inc in ("INC-104", "INC-117", "INC-125", "INC-130"):
        rows = [e for e in by_label(elements, inc, "table_row") if e.section_number == "6"]
        assert rows and rows[0].page == 7


def test_procedures_labelled(ingested):
    _, elements = ingested
    assert by_label(elements, "PROC-SAN-01", "text")[0].page == 6
    assert by_label(elements, "DISC-02", "text")[0].page == 4
    assert by_label(elements, "DIAG-FC-01", "text")[0].page == 3


def test_footer_removed(ingested):
    _, elements = ingested
    assert not any("Manuel pedagogique fictif Page" in e.text for e in elements)


def test_question_set_is_evaluation_only(ingested):
    _, elements = ingested
    q_rows = [e for e in elements if e.element_type == "table_row" and e.text and "Q01" in e.text]
    assert q_rows and all(e.role == "evaluation" for e in q_rows)


def test_index_annex_role_and_parent_links(ingested):
    _, elements = ingested
    annex_rows = [e for e in elements if e.section_number == "8" and e.element_type == "table_row"]
    assert annex_rows and all(e.role == "index" for e in annex_rows)
    al01 = by_label(elements, "AL-01", "table_row")[0]
    parent = next(e for e in elements if e.element_id == al01.parent_id)
    assert parent.label == "ALARM-TAB-01"


def test_ocr_confidence_and_content_hash(ingested):
    _, elements = ingested
    fig = by_label(elements, "FIG-02", "figure")[0]
    if fig.ocr_text:  # Tesseract installé
        assert fig.ocr_confidence and fig.ocr_confidence > 60
        assert "Fabric" in fig.ocr_text
    assert all(len(e.content_hash) == 32 for e in elements)


def test_scanned_page_is_ocred(settings, tmp_path):
    """Page scannée (image seule, sans couche texte) -> passage de texte produit par OCR."""
    import io

    import pytest
    from PIL import Image, ImageDraw

    from maintidoc.ingestion.backends import RawImage, RawPage
    from maintidoc.ingestion.ocr import ocr_page
    from maintidoc.ingestion.structurer import Structurer

    img = Image.new("RGB", (1240, 1754), "white")
    ImageDraw.Draw(img).text((100, 200), "Procedure de controle du disque B03 alarme AL-02", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    page = RawPage(number=1, width=595, height=842, images=[RawImage((0, 0, 595, 842), buf.getvalue())])
    st = Structurer(tmp_path / "scan.pdf", tmp_path, "test", page_ocr=lambda b: ocr_page(b))
    info, elements = st.run([page])
    if not elements:
        pytest.skip("Tesseract non installé")
    assert info.ocr_pages == [1] and elements[0].from_ocr


def test_provenance_metadata(ingested):
    _, elements = ingested
    for e in elements:
        assert e.document_id == "SAN-MAN-001" and e.revision == "1.1"
        assert e.page >= 1 and e.access_groups and e.source_file
    assert len({e.element_id for e in elements}) == len(elements)  # identifiants uniques


def test_pymupdf_and_pdfplumber_agree(tmp_path):
    """Sur une machine où PyMuPDF est installé, les deux moteurs doivent produire les mêmes éléments clés."""
    import pytest

    pytest.importorskip("fitz")
    from maintidoc.ingestion.backends import read_pdf
    from maintidoc.ingestion.structurer import Structurer

    from .conftest import PDF

    labels = {}
    for backend in ("pymupdf", "pdfplumber"):
        pages, name = read_pdf(PDF, backend=backend)
        _, elements = Structurer(PDF, tmp_path / backend, name).run(pages)
        labels[backend] = {e.label for e in elements if e.element_type in ("figure", "table") or e.label in
                           ("AL-01", "INC-117", "PROC-SAN-01", "DIAG-FC-01", "DISC-02")}
    expected = {"FIG-01", "FIG-02", "FIG-03", "FIG-04", "FIG-05", "ALARM-TAB-01",
                "AL-01", "INC-117", "PROC-SAN-01", "DIAG-FC-01", "DISC-02"}
    assert expected <= labels["pymupdf"], expected - labels["pymupdf"]
    assert expected <= labels["pdfplumber"]
