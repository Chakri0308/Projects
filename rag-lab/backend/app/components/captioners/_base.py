"""Base class for image describers (vision models): image bytes in, a searchable description out.

A captioner is one file: subclass ``BaseCaptioner``, implement ``describe`` (and ``available``), and decorate it
with ``@register("captioner", "<name>")``. ``describe`` is wrapped with the vision policy guard, so no image leaves
the machine while image descriptions (or all LLM calls) are switched off.
"""
from __future__ import annotations

from app.core.capability import Capability, guard_methods
from app.core.registry import Component

PROMPT_VERSION = 1  # bump when the prompt changes: cached descriptions are keyed by it

SYSTEM = ("You describe images taken from a style guide, brand guide or policy document so that they can be found "
          "by search and used to answer questions about the rules. Be factual and specific. Never invent text "
          "that is not visible in the image.")


def build_prompt(ocr_text: str = "", context: str = "", kind: str = "image") -> str:
    parts = [
        f"Describe this {kind} in 2 to 5 sentences.",
        "Say what kind of visual it is (screenshot, diagram, chart, table, logo, icon, photo, example).",
        "If it shows a do/don't, correct/incorrect or before/after example, state the rule it demonstrates.",
        "Mention colours, typography, spacing, layout and UI elements when they matter.",
    ]
    if context:
        parts.append(f"It appears in the document section: {context}.")
    if ocr_text:
        parts.append(f'Text found in the image by OCR (may contain errors): "{ocr_text[:1200]}"')
    parts.append("Answer with the description only.")
    return "\n".join(parts)


class BaseCaptioner(Capability, Component):
    policy_kind = "vision"
    default_model = ""

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        guard_methods(cls, ("describe",), "vision")

    @property
    def model_name(self) -> str:
        return getattr(self.p, "model", self.component_name)

    def describe(self, png: bytes, ocr_text: str = "", context: str = "", kind: str = "image") -> str:  # pragma: no cover
        raise NotImplementedError
