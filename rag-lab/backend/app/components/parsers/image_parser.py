"""A single image (screenshot of a rule, photo of a printed guide, a poster...) → Document.

The vision model's description becomes the first block; the text read by OCR follows as paragraphs (grouped in
reading order), so a screenshot of a page of rules chunks and retrieves like a text document.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from app.components.ocr._base import paragraphs
from app.core.registry import Component, register
from app.core.types import Block, Document
from app.core.visual import VisualProcessor, to_png


@register("parser", "image", label="Image (OCR + vision)", order=4)
class ImageParser(Component):
    """PNG, JPEG, WebP, GIF, BMP or TIFF. Text is read with OCR, and the picture is described by a vision model (llava by default)."""

    extensions = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")
    visual_aware = True

    def parse(self, data: bytes, name: str, doc_id: str, visual: Optional[VisualProcessor] = None) -> Document:
        vp = visual or VisualProcessor(doc_id)
        try:
            png = to_png(data)
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"Could not read the image: {e}") from e
        vp.plan(1)
        paras = paragraphs(vp.ocr_lines(png))
        title = Path(name).stem.replace("_", " ").replace("-", " ").strip() or "Image"
        ftxt, asset = vp.figure(png, kind="image", heading_path=[title], native_text="\n".join(paras),
                                text_inline=False)
        parts: list[str] = []
        blocks: list[Block] = []
        pos = 0

        def add(txt: str, **kw) -> None:
            nonlocal pos
            blocks.append(Block(start=pos, end=pos + len(txt), page=1, **kw))
            parts.append(txt + "\n\n")
            pos += len(txt) + 2

        add(f"# {title}", kind="heading", level=1, heading_path=[title])
        add(ftxt, kind="image", heading_path=[title], asset=asset,
            source="vision" if "\nDescription: " in ftxt else "ocr")
        for p in paras:
            add(p, kind="paragraph", heading_path=[title], source="ocr")
        if paras:
            vp.stats["ocr_images"] = max(vp.stats["ocr_images"], 1)
        return Document(id=doc_id, name=name, kind="image", text="".join(parts).rstrip("\n") + "\n", blocks=blocks,
                        pages=1)
