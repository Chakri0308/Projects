"""Document storage and chunk-set caching."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from . import visual
from .cache import DATA_DIR, cached_json, stable_hash
from .interfaces import Ctx
from .registry import all_specs, create, validate_params
from .types import Chunk, ChunkSet, Document
from .visual import Progress, VisualProcessor

_docs: dict[str, Document] = {}


def _parser_for(filename: str):
    ext = Path(filename).suffix.lower()
    for spec in all_specs()["parser"]:
        if ext in getattr(spec.cls, "extensions", ()):
            return create("parser", spec.name)
    exts = sorted({e for sp in all_specs()["parser"] for e in getattr(sp.cls, "extensions", ())})
    raise ValueError(f"Unsupported file type '{ext}'. Upload one of: {', '.join(exts)}")


def _parse(data: bytes, filename: str, doc_id: str, progress: Optional[Progress]) -> Document:
    parser = _parser_for(filename)
    vp = VisualProcessor(doc_id, progress)
    if getattr(parser, "visual_aware", False):
        doc = parser.parse(data, filename, doc_id, visual=vp)
    else:
        doc = parser.parse(data, filename, doc_id)
    if progress:
        progress({"phase": "indexing", "message": "Counting tokens and saving"})
    tok = create("tokenizer", "tiktoken")
    doc.meta["tokens"] = tok.count(doc.text)
    doc.meta["sections"] = sum(1 for b in doc.blocks if b.kind == "heading")
    doc.meta["visual"] = vp.summary()
    (DATA_DIR / "docs" / f"{doc_id}.json").write_text(doc.model_dump_json(), encoding="utf-8")
    _docs[doc_id] = doc
    return doc


def parse_upload(data: bytes, filename: str, progress: Optional[Progress] = None) -> tuple[Document, bool]:
    doc_id = stable_hash(data)
    existing = load_doc(doc_id)
    if existing:
        return existing, True
    _parser_for(filename)  # fail fast on an unsupported type, before saving anything
    ext = Path(filename).suffix.lower()
    (DATA_DIR / "uploads" / f"{doc_id}{ext}").write_bytes(data)
    return _parse(data, filename, doc_id, progress), False


def reprocess(doc_id: str, progress: Optional[Progress] = None) -> Document:
    """Parse an uploaded document again with the current OCR / vision settings (e.g. after pulling llava).

    The document keeps its id. Chunk sets get new keys (they include the visual signature), so retrieval never
    mixes old and new text. Cached OCR results and descriptions are reused.
    """
    old = load_doc(doc_id)
    if old is None:
        raise KeyError(doc_id)
    files = list((DATA_DIR / "uploads").glob(f"{doc_id}.*"))
    if not files:
        raise ValueError("The original upload is missing, so the document can't be re-processed. Upload it again.")
    return _parse(files[0].read_bytes(), old.name, doc_id, progress)


def visual_stale(doc: Document) -> bool:
    """True when re-processing would change the visual text: OCR/vision settings changed since the upload, or an
    engine that was skipped then (e.g. llava not pulled yet) is ready now."""
    v = doc.meta.get("visual") or {}
    if not v or not (v.get("images", 0) + v.get("diagrams", 0) + v.get("scanned_pages", 0)):
        return False
    return v.get("signature") != visual.signature() or _engines_ready_now(v)


def _engines_ready_now(v: dict) -> bool:
    """A skipped engine (e.g. llava not pulled at upload time) that is ready now."""
    st = visual.status()
    cfg = v.get("config") or {}
    skipped = " ".join(v.get("notes") or [])
    if cfg.get("vision") and "Image descriptions skipped" in skipped:
        prov = cfg["vision"].split(":", 1)[0]
        if any(r["name"] == prov and r["ready"] for r in st["captioners"]):
            return True
    return bool(cfg.get("ocr") and "OCR skipped" in skipped
                and any(r["name"] == cfg["ocr"] and r["ready"] for r in st["ocr"]))


def load_doc(doc_id: str) -> Optional[Document]:
    if doc_id in _docs:
        return _docs[doc_id]
    p = DATA_DIR / "docs" / f"{doc_id}.json"
    if not p.exists():
        return None
    doc = Document.model_validate_json(p.read_text(encoding="utf-8"))
    _docs[doc_id] = doc
    return doc


def list_docs() -> list[dict]:
    out = []
    for p in sorted((DATA_DIR / "docs").glob("*.json"), key=lambda p: -p.stat().st_mtime):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            out.append(doc_stats(Document.model_validate(d)))
        except Exception:
            continue
    return out


def doc_stats(doc: Document) -> dict:
    v = doc.meta.get("visual") or {}
    return {"id": doc.id, "name": doc.name, "kind": doc.kind, "pages": doc.pages,
            "tokens": doc.meta.get("tokens", 0), "sections": doc.meta.get("sections", 0),
            "chars": len(doc.text),
            "visual": {k: v.get(k, 0) for k in ("images", "diagrams", "tables", "scanned_pages", "described",
                                                 "ocr_images")} if v else None}


def get_chunkset(doc: Document, component: str, params: dict, enabled: bool = True,
                 tokenizer: str = "tiktoken") -> tuple[ChunkSet, bool]:
    tok = create("tokenizer", tokenizer)
    # documents with visual content include how it was produced, so re-processing gives new chunk keys
    vsig = [(doc.meta.get("visual") or {}).get("signature")] if (doc.meta.get("visual") or {}).get("signature") else []
    if not enabled:
        key = stable_hash(doc.id, tokenizer, "__whole__", *vsig)
        c = Chunk(id="C1", index=0, start=0, end=len(doc.text), text=doc.text, index_text=doc.text,
                  tokens=tok.count(doc.text), page=1 if doc.pages else None, heading_path=[],
                  images=doc.assets_in(0, len(doc.text)))
        return ChunkSet(key=key, doc_id=doc.id, chunks=[c]), True
    vp = validate_params("chunker", component, params).model_dump(by_alias=True)
    from .registry import get_spec

    version = getattr(get_spec("chunker", component).cls, "version", 1)  # bump to invalidate cached chunks
    key = stable_hash(doc.id, tokenizer, component, vp, version, *vsig)

    def compute():
        chunker = create("chunker", component, vp)
        chunks = chunker.chunk(doc, Ctx(doc=doc, tokenizer=tok))
        for c in chunks:
            c.images = doc.assets_in(c.start, c.end)
        return ChunkSet(key=key, doc_id=doc.id, chunks=chunks)

    return cached_json("chunks", key, compute, lambda v: v.model_dump(), ChunkSet.model_validate)
