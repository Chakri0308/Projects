"""Base class for OCR engines: image bytes in, positioned lines of text out.

An engine is one file: subclass ``BaseOCR``, implement ``read`` (and ``available``), and decorate it with
``@register("ocr", "<name>")``. ``read`` is wrapped with the OCR policy guard (``RAG_LAB_ALLOW_OCR``).
"""
from __future__ import annotations

from dataclasses import dataclass

from app.core.capability import Capability, guard_methods
from app.core.registry import Component


@dataclass
class OcrLine:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float = 1.0

    @property
    def h(self) -> float:
        return max(1.0, self.y1 - self.y0)


class BaseOCR(Capability, Component):
    policy_kind = "ocr"

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        guard_methods(cls, ("read",), "ocr")

    def read(self, png: bytes) -> list[OcrLine]:  # pragma: no cover - abstract
        raise NotImplementedError


def paragraphs(lines: list[OcrLine]) -> list[str]:
    """Group OCR lines into reading-order paragraphs.

    Lines are sorted top-to-bottom (left-to-right within a row). A new paragraph starts when the vertical gap to
    the previous line is larger than ~0.8 line heights, or the line starts far to the left/right of the previous
    one (a new column or a table cell).
    """
    rows = sorted((ln for ln in lines if ln.text.strip()), key=lambda ln: (round(ln.y0 / max(ln.h * 0.6, 1)), ln.x0))
    out: list[list[str]] = []
    prev: OcrLine | None = None
    for ln in rows:
        new = prev is None
        if prev is not None:
            gap = ln.y0 - prev.y1
            same_row = abs(ln.y0 - prev.y0) < prev.h * 0.5
            if same_row:
                out[-1][-1] += "  " + ln.text.strip()  # cells on one row stay on one line
                prev = ln
                continue
            new = gap > prev.h * 0.8 or abs(ln.x0 - prev.x0) > prev.h * 6
        if new:
            out.append([ln.text.strip()])
        else:
            out[-1].append(ln.text.strip())
        prev = ln
    return [" ".join(p).strip() for p in out if " ".join(p).strip()]
