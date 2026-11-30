"""PDF → Document, including the visual parts of the page.

Per page, in reading order:

* **text** blocks (font size/weight → heading levels, as before),
* **tables** (``page.find_tables``) as Markdown tables, so rows and columns survive chunking,
* **images** (photos, screenshots, do/don't examples) rendered and turned into text by OCR + a vision model,
* **diagrams** drawn with vector paths (flow charts, charts): rendered and described; their labels come from the
  PDF's own text layer, which is exact,
* **scanned pages** (no text layer): the whole page is OCR'd; line heights feed the same heading detection.

Logos and other images repeated on many pages are skipped, as are tiny icons. See ``app.core.visual``.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Optional

from pydantic import BaseModel, Field

from app.core.registry import Component, register
from app.core.types import Block, Document
from app.core.visual import VisualProcessor


def _area(r) -> float:
    return 0.0 if r.is_empty else r.width * r.height


def _center_in(b, r) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1


def _overlap(a, b) -> float:
    """Share of ``a``'s area covered by ``b``."""
    inter = a & b
    return 0.0 if inter.is_empty or a.is_empty else _area(inter) / max(_area(a), 1e-6)


@register("parser", "pymupdf", label="PDF (PyMuPDF)", order=2)
class PdfParser(Component):
    """Extracts PDF text with PyMuPDF (page numbers, headings from font size/weight), tables as Markdown, and describes images, diagrams and scanned pages with OCR + a vision model."""

    extensions = (".pdf",)
    visual_aware = True
    version = 2

    class Params(BaseModel):
        heading_size_ratio: float = Field(1.15, ge=1.0, le=2.0, description="Font size / body size to count as heading")
        tables: bool = Field(True, description="Extract tables as Markdown tables")
        images: bool = Field(True, description="Describe embedded images (OCR + vision model)")
        diagrams: bool = Field(True, description="Render and describe vector diagrams (flow charts, charts)")
        scanned_pages: bool = Field(True, description="OCR pages that have no text layer")
        min_image_px: int = Field(48, ge=8, le=1000, description="Skip images smaller than this (icons, bullets)")
        max_figures: int = Field(80, ge=0, le=1000, description="Upper bound of images/diagrams described per document")
        dpi: int = Field(150, ge=72, le=300, description="Render resolution for images and diagrams")

    # ------------------------------------------------------------------ page analysis
    def _repeated(self, pdf) -> set[int]:
        """xrefs of images that appear on many pages (logos, headers, page decorations)."""
        pages_with: Counter = Counter()
        for page in pdf:
            for x in {info.get("xref") for info in page.get_image_info(xrefs=True)}:
                if x:
                    pages_with[x] += 1
        n = len(pdf)
        return {x for x, c in pages_with.items() if c >= 3 and c >= 0.3 * n}

    def _page_items(self, page, pno: int, repeated: set[int], vp: VisualProcessor) -> list[dict[str, Any]]:
        import fitz

        p = self.p
        prect = page.rect
        parea = max(_area(prect), 1.0)
        d = page.get_text("dict")
        texts = []  # native text blocks
        for b in d.get("blocks", []):
            if b.get("type") != 0:
                continue
            lines_txt, sizes, bold_chars, total_chars = [], [], 0, 0
            for ln in b.get("lines", []):
                t = "".join(s["text"] for s in ln.get("spans", []))
                for s in ln.get("spans", []):
                    n = len(s["text"].strip())
                    sizes.append((round(s["size"], 1), n))
                    total_chars += n
                    if s.get("flags", 0) & 16 or "bold" in s.get("font", "").lower():
                        bold_chars += n
                if t.strip():
                    lines_txt.append(t.strip())
            if not lines_txt:
                continue
            texts.append({"kind": "text", "text": " ".join(lines_txt) if len(lines_txt) > 1 else lines_txt[0],
                          "size": max((s for s, _ in sizes), default=0), "sizes": sizes,
                          "bold": total_chars > 0 and bold_chars / total_chars > 0.8,
                          "bbox": b["bbox"], "y0": b["bbox"][1], "source": None})
        native_chars = sum(len(t["text"]) for t in texts)
        visuals: list[dict[str, Any]] = []

        # --- scanned page: no text layer, mostly picture -> OCR the whole page
        infos = page.get_image_info(xrefs=True)
        img_cover = sum(_overlap(fitz.Rect(i["bbox"]) & prect, prect) for i in infos)
        if p.scanned_pages and native_chars < 30 and img_cover > 0.3:
            vp.stats["scanned_pages"] += 1
            zoom = 200 / 72
            png = page.get_pixmap(dpi=200, alpha=False).tobytes("png")
            lines = vp.ocr_lines(png)
            out = self._ocr_items(lines, zoom)
            if sum(len(t["text"]) for t in out) < 40:  # a picture page (or OCR unavailable): describe it instead
                out.append({"kind": "figure", "fkind": "scanned page", "png": png, "y0": 0.0, "native": ""})
            return out

        # --- tables
        table_rects = []
        if p.tables:
            try:
                for t in page.find_tables().tables:
                    if t.row_count < 2 or t.col_count < 2:
                        continue
                    cells = [c for row in (t.extract() or []) for c in row]
                    empty = sum(1 for c in cells if c is None or not str(c).strip())
                    if not cells or empty / len(cells) > 0.4:  # boxes of a diagram or a layout frame, not data
                        continue
                    md = t.to_markdown().strip()
                    if not md:
                        continue
                    r = fitz.Rect(t.bbox)
                    table_rects.append(r)
                    visuals.append({"kind": "table", "text": md, "y0": r.y0})
            except Exception as e:  # noqa: BLE001
                vp._note(f"table detection failed on page {pno}: {type(e).__name__}")

        # --- embedded images
        image_rects = []
        if p.images:
            seen = set()
            for info in infos:
                r = fitz.Rect(info["bbox"]) & prect
                if r.is_empty:
                    continue
                key = (info.get("xref"), round(r.x0), round(r.y0))
                if key in seen:
                    continue
                seen.add(key)
                px_w, px_h = r.width * p.dpi / 72, r.height * p.dpi / 72
                if min(px_w, px_h) < p.min_image_px or min(info.get("width", 0), info.get("height", 0)) < p.min_image_px:
                    vp.stats["skipped_small"] += 1
                    continue
                if info.get("xref") in repeated and _area(r) < 0.15 * parea:
                    vp.stats["skipped_repeated"] += 1
                    continue
                if any(_overlap(r, tr) > 0.8 for tr in table_rects):
                    continue
                image_rects.append(r)
                # render at the image's own resolution (OCR loses spaces and small text when downsampled)
                native_dpi = info.get("width", 0) / max(r.width / 72, 1e-6)
                visuals.append({"kind": "figure", "fkind": "image", "rect": r, "y0": r.y0, "native": "",
                                "dpi": int(min(max(p.dpi, native_dpi), 300))})

        # --- vector diagrams
        claimed: set[int] = set()  # text blocks that belong to a diagram (become its labels)
        if p.diagrams:
            try:
                drawings = page.get_drawings()
                clusters = page.cluster_drawings(drawings=drawings) if len(drawings) >= 6 else []
            except Exception:  # noqa: BLE001
                drawings, clusters = [], []
            for r in clusters:
                r = fitz.Rect(r) & prect
                if r.width < 60 or r.height < 40 or _area(r) > 0.9 * parea:
                    continue
                if any(_overlap(r, o) > 0.5 for o in table_rects + image_rects):
                    continue
                n_paths = sum(1 for dr in drawings if fitz.Rect(dr["rect"]).intersects(r))
                if n_paths < 6:
                    continue
                inside = [i for i, t in enumerate(texts) if _center_in(t["bbox"], r)]
                text_area = sum(_area(fitz.Rect(texts[i]["bbox"])) for i in inside)
                if text_area > 0.6 * _area(r):  # a shaded text box / callout, not a diagram
                    continue
                claimed.update(inside)
                visuals.append({"kind": "figure", "fkind": "diagram", "rect": r + (-4, -4, 4, 4), "y0": r.y0,
                                "native": "\n".join(texts[i]["text"] for i in inside)})

        flow = [t for i, t in enumerate(texts)
                if i not in claimed and not any(_center_in(t["bbox"], tr) for tr in table_rects)]
        # render figures now (needs the page); describe later with heading context
        for v in visuals:
            if v["kind"] == "figure":
                v["png"] = page.get_pixmap(clip=v.pop("rect") & prect, dpi=v.pop("dpi", p.dpi), alpha=False).tobytes("png")
        # merge: each visual goes before the first text block that starts below it (keeps column order)
        out: list[dict[str, Any]] = []
        vis = sorted(visuals, key=lambda v: v["y0"])
        for t in flow:
            while vis and vis[0]["y0"] <= t["y0"] + 2:
                out.append(vis.pop(0))
            out.append(t)
        out.extend(vis)
        return out

    @staticmethod
    def _ocr_items(lines, zoom: float) -> list[dict[str, Any]]:
        """OCR lines → text items with a font size estimate (line height in points), for heading detection."""
        rows = sorted((ln for ln in lines if ln.text.strip()), key=lambda ln: (ln.y0, ln.x0))
        paras: list[list] = []
        for ln in rows:
            prev = paras[-1][-1] if paras else None
            if prev is not None and abs(ln.y0 - prev.y0) < prev.h * 0.5:
                paras[-1].append(ln)  # same row
                continue
            if prev is None or ln.y0 - prev.y1 > prev.h * 0.8 or abs(ln.h - prev.h) > 0.35 * prev.h:
                paras.append([ln])
            else:
                paras[-1].append(ln)
        out = []
        for ps in paras:
            text = " ".join(ln.text.strip() for ln in ps).strip()
            if not text:
                continue
            size = round(sum(ln.h for ln in ps) / len(ps) / zoom * 0.75, 1)  # cap height ≈ 0.75 × font size
            out.append({"kind": "text", "text": text, "size": size, "sizes": [(size, len(text))], "bold": False,
                        "y0": ps[0].y0 / zoom, "source": "ocr"})
        return out

    # ------------------------------------------------------------------ parse
    def parse(self, data: bytes, name: str, doc_id: str, visual: Optional[VisualProcessor] = None) -> Document:
        import fitz  # pymupdf

        vp = visual or VisualProcessor(doc_id)
        pdf = fitz.open(stream=data, filetype="pdf")
        repeated = self._repeated(pdf) if self.p.images else set()
        pages: list[tuple[int, list[dict]]] = []
        for pno, page in enumerate(pdf, start=1):
            vp.page_progress(pno, len(pdf))
            pages.append((pno, self._page_items(page, pno, repeated, vp)))
        n_fig = sum(1 for _, items in pages for it in items if it["kind"] == "figure")
        vp.plan(min(n_fig, self.p.max_figures))
        if n_fig > self.p.max_figures:
            vp._note(f"{n_fig} images/diagrams found; only the first {self.p.max_figures} were described "
                     "(raise max_figures on the PDF parser to describe more)")

        ratio = self.p.heading_size_ratio
        scales: dict[Optional[str], tuple[float, list[float]]] = {}  # source -> (body size, heading sizes)
        for src in {it.get("source") for _, items in pages for it in items if it["kind"] == "text"}:
            sizes: Counter = Counter()
            for _, items in pages:
                for it in items:
                    if it["kind"] == "text" and it.get("source") == src:
                        for sz, n in it.get("sizes", []):
                            sizes[sz] += n
            body_ = sizes.most_common(1)[0][0] if sizes else 10
            scales[src] = (body_, sorted({round(it["size"], 1) for _, items in pages for it in items
                                          if it["kind"] == "text" and it.get("source") == src
                                          and it["size"] >= body_ * ratio}, reverse=True))

        text_parts: list[str] = []
        blocks: list[Block] = []
        path: list[tuple[int, str]] = []
        pos = 0
        figures = tables = 0

        def add(txt: str, block: Block) -> None:
            nonlocal pos
            block.start = pos
            text_parts.append(txt)
            pos += len(txt)
            block.end = pos
            blocks.append(block)
            text_parts.append("\n\n")
            pos += 2

        for pno, items in pages:
            for it in items:
                hp = [p_[1] for p_ in path]
                if it["kind"] == "table":
                    tables += 1
                    vp.stats["tables"] += 1
                    add(f"[Table {tables} · page {pno}]\n{it['text']}",
                        Block(kind="table", start=0, end=0, page=pno, heading_path=hp, source="table"))
                    continue
                if it["kind"] == "figure":
                    figures += 1
                    if figures > self.p.max_figures:
                        continue
                    txt, asset = vp.figure(it["png"], kind=it["fkind"], page=pno, heading_path=hp,
                                           native_text=it.get("native", ""))
                    src = "vision" if "\nDescription: " in txt else ("native" if it.get("native") else "ocr")
                    add(txt, Block(kind="image", start=0, end=0, page=pno, heading_path=hp, asset=asset, source=src))
                    continue
                txt, sz, bold = it["text"], it["size"], it["bold"]
                body, heading_sizes = scales[it.get("source")]
                is_heading = len(txt) < 120 and (sz >= body * ratio or (bold and len(txt) < 80 and not txt.endswith(".")))
                if is_heading:
                    if round(sz, 1) in heading_sizes:
                        level = min(heading_sizes.index(round(sz, 1)) + 1, 6)
                    else:
                        level = min(len(heading_sizes) + 1, 6)
                    while path and path[-1][0] >= level:
                        path.pop()
                    path.append((level, txt))
                    add(txt, Block(kind="heading", start=0, end=0, page=pno, level=level,
                                   heading_path=[p_[1] for p_ in path], source=it.get("source")))
                else:
                    add(txt, Block(kind="paragraph", start=0, end=0, page=pno, heading_path=hp, source=it.get("source")))
        return Document(id=doc_id, name=name, kind="pdf", text="".join(text_parts), blocks=blocks, pages=len(pdf))
