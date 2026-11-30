"""Visual content → text, so images, diagrams, tables and scanned pages become searchable like any other text.

Every parser that meets an image hands it to a ``VisualProcessor``. For each image it:

1. saves a PNG under ``data/assets/<doc_id>/`` (the UI shows it next to the chunk that contains it),
2. reads the text in it with an OCR engine (RapidOCR by default: local, bundled models),
3. asks a vision model for a description (llava via Ollama by default: local),
4. returns a text block such as::

       [Figure 3 · page 4 · diagram]
       Description: A flow chart showing ...
       Text in image: Draft → Review → Publish

That block is inserted into ``Document.text`` at the image's position, so chunking, BM25, embeddings, citations,
the question generator and evals all work on visual content without any special cases.

Both model calls are cached by image hash + engine/model + prompt version (``data/visual``), so re-processing a
document, or the same logo on 40 pages, costs one call. Anything unavailable (policy off, model not pulled, Ollama
down) is skipped with a note: the document still ingests, just with less visual text.
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any, Optional

from . import settings
from .cache import DATA_DIR, stable_hash
from .registry import create, get_spec
from .settings import Unavailable

log = logging.getLogger("rag_lab.visual")

VISUAL_VERSION = 1  # bump when the generated block format changes (re-processing then produces new chunk keys)
MAX_SIDE_PX = 1600  # larger images are downscaled before OCR / vision (keeps llava fast, OCR unaffected)

Progress = Callable[[dict], None]


def current_config() -> dict[str, Any]:
    """What visual processing would do right now (policy + chosen engines)."""
    s = settings.get()
    return {
        "ocr": s["ocr_engine"] if settings.ocr_allowed() and s["ocr_engine"] not in ("", "none") else None,
        "vision": (f"{s['vision_provider']}:{s['vision_model']}"
                   if settings.vision_allowed() and s["vision_provider"] not in ("", "none") else None),
    }


def signature(cfg: Optional[dict] = None) -> str:
    from app.components.captioners._base import PROMPT_VERSION

    cfg = cfg or current_config()
    return stable_hash(VISUAL_VERSION, PROMPT_VERSION, cfg.get("ocr"), cfg.get("vision"), n=10)


def status() -> dict[str, Any]:
    """Readiness of OCR engines and vision captioners, for the Settings dialog."""
    from .registry import all_specs

    s = settings.get()
    rows: dict[str, list[dict]] = {"ocr": [], "captioners": []}
    for kind, key in (("ocr", "ocr"), ("captioner", "captioners")):
        for sp in all_specs()[kind]:
            try:
                params = {"model": s["vision_model"]} if kind == "captioner" and s["vision_provider"] == sp.name else {}
                ok, why = create(kind, sp.name, params).ready()
            except Exception as e:  # noqa: BLE001
                ok, why = False, str(e)
            rows[key].append({"name": sp.name, "label": sp.label, "description": sp.description, "ready": ok,
                              "detail": why, "default_model": getattr(sp.cls, "default_model", "")})
    return {**rows, "config": current_config(), "signature": signature()}


def _downscale(png: bytes) -> bytes:
    import fitz

    pix = fitz.Pixmap(png)
    side = max(pix.width, pix.height)
    if side <= MAX_SIDE_PX:
        return png
    f = MAX_SIDE_PX / side
    # PyMuPDF has no resize: draw the pixmap onto a page at the target size and render it
    doc = fitz.open()
    page = doc.new_page(width=pix.width * f, height=pix.height * f)
    page.insert_image(page.rect, pixmap=pix)
    return page.get_pixmap(alpha=False).tobytes("png")


def to_png(data: bytes) -> bytes:
    """Any raster image (PNG, JPEG, WebP, GIF, BMP, TIFF...) → PNG bytes, flattened onto white."""
    import fitz

    try:
        pix = fitz.Pixmap(data)
    except Exception:  # noqa: BLE001 - formats Pixmap can't read directly (GIF, WebP...): open as an image document
        doc = fitz.open(stream=data)
        return doc[0].get_pixmap(alpha=False).tobytes("png")
    if pix.colorspace is not None and pix.colorspace.n not in (1, 3):  # CMYK etc.
        pix = fitz.Pixmap(fitz.csRGB, pix)
    if pix.alpha:  # flatten transparency onto white (dropping alpha would turn transparent areas black)
        doc = fitz.open()
        page = doc.new_page(width=pix.width, height=pix.height)
        page.insert_image(page.rect, pixmap=pix)
        return page.get_pixmap(alpha=False).tobytes("png")
    return pix.tobytes("png")


def _one_line(text: str, sep: str = " ") -> str:
    return sep.join(" ".join(ln.split()) for ln in text.splitlines() if ln.strip())


class VisualProcessor:
    """Per-document helper used by the parsers. Not thread-safe; one per parse."""

    def __init__(self, doc_id: str, progress: Optional[Progress] = None, cfg: Optional[dict] = None):
        self.doc_id = doc_id
        self.progress = progress
        self.cfg = cfg or current_config()
        self.dir = DATA_DIR / "assets" / doc_id
        self.n_figures = 0
        self.stats = {"images": 0, "diagrams": 0, "tables": 0, "scanned_pages": 0, "ocr_images": 0,
                      "described": 0, "skipped_small": 0, "skipped_repeated": 0, "cache_hits": 0}
        self.notes: list[str] = []
        self._ocr = None
        self._cap = None
        self._ocr_off: Optional[str] = None if self.cfg["ocr"] else (
            settings.POLICY_OCR if not settings.ocr_allowed() else "no OCR engine selected")
        self._cap_off: Optional[str] = None if self.cfg["vision"] else (
            settings.POLICY_VISION if not settings.vision_allowed() else "no vision model selected")
        self._total = 0
        self._done = 0
        self._t0 = time.perf_counter()

    # ------------------------------------------------------------------ engines
    def _note(self, msg: str) -> None:
        if msg not in self.notes:
            self.notes.append(msg)
            log.info("%s: %s", self.doc_id, msg)

    def _ocr_engine(self):
        if self._ocr_off:
            self._note(f"OCR skipped: {self._ocr_off}")
            return None
        if self._ocr is None:
            try:
                self._ocr = create("ocr", self.cfg["ocr"], {})
                ok, why = self._ocr.ready()
            except KeyError as e:
                ok, why = False, str(e)
            if not ok:
                self._ocr_off = why
                return self._ocr_engine()
        return self._ocr

    def _captioner(self):
        if self._cap_off:
            self._note(f"Image descriptions skipped: {self._cap_off}")
            return None
        if self._cap is None:
            provider, _, model = self.cfg["vision"].partition(":")
            try:
                fields = get_spec("captioner", provider).params_model.model_fields
                self._cap = create("captioner", provider, {"model": model} if model and "model" in fields else {})
                ok, why = self._cap.ready()
            except KeyError as e:
                ok, why = False, str(e)
            if not ok:
                self._cap_off = why
                return self._captioner()
        return self._cap

    # ------------------------------------------------------------------ progress
    def plan(self, n: int) -> None:
        """Tell the processor how many visuals to expect (for progress)."""
        self._total += n

    def tick(self, what: str, **extra) -> None:
        if self.progress:
            self.progress({"phase": "visual", "done": self._done, "total": max(self._total, self._done),
                           "message": what, "elapsed_s": round(time.perf_counter() - self._t0, 1), **extra})

    def page_progress(self, page: int, pages: int) -> None:
        if self.progress:
            self.progress({"phase": "pages", "done": page, "total": pages, "message": f"Reading page {page}/{pages}",
                           "elapsed_s": round(time.perf_counter() - self._t0, 1)})

    # ------------------------------------------------------------------ cached model calls
    def _cached(self, kind: str, key: str, fn: Callable[[], str]) -> str:
        path = DATA_DIR / "visual" / f"{kind}-{key}.json"
        if path.exists():
            try:
                self.stats["cache_hits"] += 1
                return json.loads(path.read_text(encoding="utf-8"))["text"]
            except Exception:  # noqa: BLE001
                pass
        text = fn()
        path.write_text(json.dumps({"text": text}), encoding="utf-8")
        return text

    def ocr_lines(self, png: bytes):
        """Positioned OCR lines (for scanned pages), or [] when OCR is unavailable."""
        from app.components.ocr._base import OcrLine

        eng = self._ocr_engine()
        if eng is None:
            return []
        key = stable_hash(png, self.cfg["ocr"], eng.p.model_dump(), "lines")

        def run():
            return json.dumps([ln.__dict__ for ln in eng.read(png)])

        try:
            return [OcrLine(**d) for d in json.loads(self._cached("ocr", key, run))]
        except Unavailable as e:
            self._ocr_off = e.reason
            self._note(f"OCR skipped: {e.reason}")
        except Exception as e:  # noqa: BLE001
            self._note(f"OCR failed on an image: {type(e).__name__}: {str(e)[:160]}")
        return []

    def ocr_text(self, png: bytes) -> str:
        from app.components.ocr._base import paragraphs

        return "\n".join(paragraphs(self.ocr_lines(png)))

    def describe(self, png: bytes, ocr_text: str, context: str, kind: str) -> str:
        cap = self._captioner()
        if cap is None:
            return ""
        from app.components.captioners._base import PROMPT_VERSION

        key = stable_hash(png, self.cfg["vision"], PROMPT_VERSION, ocr_text[:1200], context, kind)
        try:
            text = self._cached("caption", key, lambda: cap.describe(png, ocr_text=ocr_text, context=context, kind=kind))
            if text:
                self.stats["described"] += 1
            return text
        except Unavailable as e:
            self._cap_off = e.reason
            self._note(f"Image descriptions skipped: {e.reason}")
        except Exception as e:  # noqa: BLE001
            self._note(f"Vision model failed on an image: {type(e).__name__}: {str(e)[:160]}")
        return ""

    # ------------------------------------------------------------------ figures
    def save_asset(self, png: bytes) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        name = f"{stable_hash(png, n=12)}.png"
        path = self.dir / name
        if not path.exists():
            path.write_bytes(png)
        return f"{self.doc_id}/{name}"

    def figure(self, png: bytes, *, kind: str = "image", page: Optional[int] = None,
               heading_path: Optional[list[str]] = None, alt: str = "", native_text: str = "",
               text_inline: bool = True) -> tuple[str, str]:
        """Process one image. Returns (block text, asset id).

        ``native_text`` is text the source already holds for this region (e.g. labels of a vector diagram in a
        PDF). It is exact, so it is used instead of OCR. ``text_inline=False`` leaves the image's text out of the
        block (the caller adds it as separate paragraphs); it is still given to the vision model as a hint.
        The block is kept on few lines so Markdown never reads OCR'd text as headings or lists.
        """
        self.n_figures += 1
        n = self.n_figures
        label = f"Figure {n}" + (f" · page {page}" if page else "") + f" · {kind}"
        self.tick(f"{label}: reading", figure=n)
        try:
            png = _downscale(png)
        except Exception:  # noqa: BLE001
            pass
        asset = self.save_asset(png)
        self.stats["diagrams" if kind == "diagram" else "images"] += 1
        text_in = native_text.strip()
        if not text_in:
            text_in = self.ocr_text(png)
            if text_in:
                self.stats["ocr_images"] += 1
        context = " > ".join(heading_path or [])
        cap_name = self.cfg["vision"] or ""
        if self._captioner() is not None:
            self.tick(f"{label}: describing with {cap_name.split(':', 1)[-1]}", figure=n)
        desc = self.describe(png, text_in, context, kind)
        self._done += 1
        self.tick(f"{label}: done", figure=n)
        lines = [f"[{label}]"]
        if alt.strip():
            lines.append(f"Caption: {_one_line(alt)}")
        if desc:
            lines.append(f"Description: {_one_line(desc)}")
        if text_in and text_inline:
            lines.append(f"Text in image: {_one_line(text_in, ' / ')}")
        if len(lines) == 1 and not (text_in and not text_inline):
            lines.append("(not described: OCR and image descriptions are unavailable)")
        return "\n".join(lines), asset

    def summary(self) -> dict[str, Any]:
        return {"signature": signature(self.cfg), "config": self.cfg, **self.stats, "notes": self.notes,
                "seconds": round(time.perf_counter() - self._t0, 1)}
