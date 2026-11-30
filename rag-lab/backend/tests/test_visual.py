"""Visual content: tables, images, diagrams and scanned pages become searchable text (OCR + vision model).

The vision model is replaced by a fake captioner (llava may not be pulled on the test machine); OCR is the real
RapidOCR engine.
"""
import base64
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.components.captioners._base import BaseCaptioner
from app.core.registry import register

from .visual_fixtures import build_pdf, text_png

CALLS: list[dict] = []


@register("captioner", "fake", label="Fake vision (tests)", order=99)
class FakeVision(BaseCaptioner):
    """Returns a fixed description and records every call."""

    def describe(self, png, ocr_text="", context="", kind="image"):
        CALLS.append({"kind": kind, "ocr": ocr_text, "context": context})
        return f"A {kind} illustrating the rule for {context or 'the document'}.\n- second line"


@pytest.fixture()
def vision(monkeypatch):
    """Vision on (fake captioner), OCR on, fresh call log."""
    monkeypatch.setenv("VISION_PROVIDER", "fake")
    monkeypatch.setenv("VISION_MODEL", "fake-1")
    for k in ("RAG_LAB_ALLOW_LLM", "RAG_LAB_ALLOW_VISION", "RAG_LAB_ALLOW_OCR", "RAG_LAB_OFFLINE"):
        monkeypatch.delenv(k, raising=False)
    CALLS.clear()
    return CALLS


def _parse(data: bytes, name: str):
    from app.core.documents import parse_upload

    events = []
    doc, _ = parse_upload(data, name, events.append)
    return doc, events


def _block_text(doc, kind):
    return [doc.text[b.start:b.end] for b in doc.blocks if b.kind == kind]


# ------------------------------------------------------------------ PDF
def test_pdf_tables_images_diagrams_and_scans(vision):
    doc, events = _parse(build_pdf() + b"%v1", "guide.pdf")
    v = doc.meta["visual"]
    assert (v["images"], v["diagrams"], v["tables"], v["scanned_pages"]) == (1, 1, 1, 1)

    # table -> Markdown rows (data survives chunking)
    (table,) = _block_text(doc, "table")
    assert "|Ocean|#255BE3|Primary buttons|" in table

    # image: OCR reads the rule; the vision model describes it with the section as context
    figs = [b for b in doc.blocks if b.kind == "image"]
    img = doc.text[figs[0].start:figs[0].end]
    assert "Click Here To Submit" in img and "Description: A image illustrating" in img
    assert "\n- second line" not in img, "descriptions are kept on one line (no stray Markdown lists)"
    assert figs[0].source == "vision" and figs[0].heading_path[-1] == "1. Buttons"

    # diagram labels come from the PDF text layer (exact), not OCR, and leave the normal text flow
    dia = doc.text[figs[1].start:figs[1].end]
    assert "diagram" in dia and "Draft" in dia and "Publish" in dia
    assert not any(doc.text[b.start:b.end] == "Draft" for b in doc.blocks if b.kind == "paragraph")
    assert {c["kind"] for c in vision} == {"image", "diagram"}

    # scanned page: OCR'd, with its heading detected from line height
    heads = [doc.text[b.start:b.end] for b in doc.blocks if b.kind == "heading" and b.page == 2]
    assert heads == ["4. Dates"]
    assert any("3 March 2025" in t for t in _block_text(doc, "paragraph"))

    # progress events: pages first, then each figure
    phases = [e["phase"] for e in events]
    assert phases[0] == "pages" and "visual" in phases and phases[-1] == "indexing"


def test_chunks_carry_their_figures_and_bm25_finds_them(vision):
    from app.core.documents import get_chunkset
    from app.core.types import QueryBundle

    from .helpers import Ctx

    doc, _ = _parse(build_pdf() + b"%v2", "guide.pdf")
    cs, _ = get_chunkset(doc, "heading_aware", {"chunk_size_tokens": 128, "overlap_tokens": 0})
    with_imgs = [c for c in cs.chunks if c.images]
    assert len(with_imgs) >= 2 and all(a.startswith(doc.id + "/") for c in with_imgs for a in c.images)
    from app.core.registry import create

    tok = create("tokenizer", "tiktoken")
    q = "What should the submit button say instead of click here?"
    import asyncio

    out = asyncio.run(create("retriever", "bm25", {"top_k": 3}).retrieve(
        QueryBundle(original=q, queries=[q], dense_queries=[q]), cs, Ctx(doc, tok)))
    top = cs.by_id()[out.lists["bm25"][0].chunk_id]
    assert "Click Here To Submit" in top.text and top.images


def test_descriptions_are_cached_across_reprocessing(vision):
    from app.core.documents import reprocess

    doc, _ = _parse(build_pdf() + b"%v3", "guide.pdf")
    n = len(vision)
    again = reprocess(doc.id)
    assert len(vision) == n, "re-processing reuses cached OCR and descriptions"
    assert again.text == doc.text and again.meta["visual"]["cache_hits"] >= 2


# ------------------------------------------------------------------ policy
def test_vision_policy_blocks_model_calls(vision, monkeypatch):
    monkeypatch.setenv("RAG_LAB_ALLOW_VISION", "false")
    doc, _ = _parse(build_pdf() + b"%v4", "guide.pdf")
    assert not vision
    img = _block_text(doc, "image")[0]
    assert "Description:" not in img and "Click Here To Submit" in img, "OCR still works without vision"
    assert any("Image descriptions skipped" in n for n in doc.meta["visual"]["notes"])


def test_no_llm_mode_also_stops_vision(vision, monkeypatch):
    monkeypatch.setenv("RAG_LAB_ALLOW_LLM", "false")
    _parse(build_pdf() + b"%v5", "guide.pdf")
    assert not vision


def test_vision_guard_blocks_direct_calls(vision, monkeypatch):
    from app.core.registry import create
    from app.core.settings import Unavailable

    monkeypatch.setenv("RAG_LAB_ALLOW_VISION", "false")
    with pytest.raises(Unavailable):
        create("captioner", "fake").describe(b"")
    assert not vision


def test_ocr_policy_off(vision, monkeypatch):
    monkeypatch.setenv("RAG_LAB_ALLOW_OCR", "false")
    monkeypatch.setenv("RAG_LAB_ALLOW_VISION", "false")
    doc, _ = _parse(build_pdf() + b"%v6", "guide.pdf")
    assert "Click Here To Submit" not in doc.text
    assert "not described" in _block_text(doc, "image")[0]
    assert "|Ocean|#255BE3|" in doc.text, "tables need no model"


# ------------------------------------------------------------------ Markdown, bundles, images
def test_markdown_data_uri_image(vision):
    png = text_png(["Use the Oxford comma"])
    b64 = base64.b64encode(png).decode()
    md = f"# Guide\n\n## Lists\n\nSee the example.\n\n![comma example](data:image/png;base64,{b64})\n\nMore text.\n"
    doc, _ = _parse(md.encode(), "g.md")
    assert b64[:40] not in doc.text and "embedded-image-1" in doc.text
    (fig,) = [b for b in doc.blocks if b.kind == "image"]
    t = doc.text[fig.start:fig.end]
    assert t.startswith("[Figure 1 · image]") and "Caption: comma example" in t and "Oxford comma" in t
    assert fig.heading_path == ["Guide", "Lists"] and fig.asset
    assert vision[0]["context"] == "Guide > Lists"


def test_markdown_without_images_is_unchanged(vision):
    src = "# Title\n\nPlain ![remote](https://example.com/x.png) text.\n"
    doc, _ = _parse(src.encode(), "plain.md")
    assert doc.text == src and not vision
    assert any("could not be loaded" in n for n in doc.meta["visual"]["notes"])


def test_zip_bundle_resolves_relative_images(vision):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("guide/README.md", "# Brand\n\n## Logo\n\n![logo spacing](img/logo%20space.png)\n")
        z.writestr("guide/img/logo space.png", text_png(["Keep 24px clear space"]))
    doc, _ = _parse(buf.getvalue(), "brand.zip")
    assert "Keep 24px clear space" in doc.text and doc.meta["bundle_main"] == "guide/README.md"
    assert [b.heading_path for b in doc.blocks if b.kind == "image"] == [["Brand", "Logo"]]


def test_zip_without_markdown_is_rejected(vision):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.txt", "x")
    with pytest.raises(ValueError, match="no Markdown"):
        _parse(buf.getvalue(), "x.zip")


def test_standalone_image_upload(vision):
    png = text_png(["Headings", "Use sentence case for all headings.", "Never end a heading with a period."],
                   h=260)
    doc, _ = _parse(png, "heading_rules.png")
    assert doc.kind == "image" and doc.blocks[0].kind == "heading" and doc.blocks[1].kind == "image"
    assert "Description:" in doc.text and "Text in image" not in doc.text  # OCR text follows as paragraphs
    assert any("sentence case" in t for t in _block_text(doc, "paragraph"))


def test_unsupported_type_lists_supported_ones():
    from app.core.documents import parse_upload

    with pytest.raises(ValueError, match=r"\.pdf.*|.*\.png"):
        parse_upload(b"x", "notes.docx")


# ------------------------------------------------------------------ API
def _sse(text):
    out, ev = [], None
    for line in text.splitlines():
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            out.append((ev, json.loads(line[5:])))
    return out


def test_api_stream_upload_assets_and_reprocess(vision):
    from app.main import app

    with TestClient(app) as c:
        r = c.post("/api/documents/stream", files={"file": ("api.pdf", build_pdf() + b"%api", "application/pdf")})
        evs = _sse(r.text)
        assert any(e == "progress" for e, _ in evs)
        res = evs[-1][1]
        assert evs[-1][0] == "result" and res["visual"]["images"] == 1 and res["visual"]["described"] == 2
        d = c.get(f"/api/documents/{res['id']}").json()
        assert d["visual_detail"]["stale"] is False
        asset = next(b["asset"] for b in d["blocks"] if b.get("asset"))
        doc_id, name = asset.split("/")
        img = c.get(f"/api/documents/{doc_id}/assets/{name}")
        assert img.status_code == 200 and img.content[:4] == b"\x89PNG"
        assert c.get(f"/api/documents/{doc_id}/assets/..%2Fx.png").status_code in (400, 404)
        rp = _sse(c.post(f"/api/documents/{res['id']}/reprocess").text)
        assert rp[-1][0] == "result" and rp[-1][1]["id"] == res["id"]
        st = c.get("/api/visual/status").json()
        assert {r["name"] for r in st["ocr"]} >= {"rapidocr", "tesseract"}
        assert st["config"] == {"ocr": "rapidocr", "vision": "fake:fake-1"}
        bad = _sse(c.post("/api/documents/stream", files={"file": ("x.docx", b"x")}).text)
        assert "Unsupported" in bad[-1][1]["error"]


def test_settings_api_validates_visual_engines(vision):
    from app.main import app

    with TestClient(app) as c:
        assert c.put("/api/settings", json={"ocr_engine": "nope"}).status_code == 400
        assert c.put("/api/settings", json={"vision_provider": "nope"}).status_code == 400
