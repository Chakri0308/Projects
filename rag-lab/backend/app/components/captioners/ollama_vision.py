import base64
import os

import httpx
from pydantic import BaseModel, Field

from app.components.llms.ollama_llm import ollama_base, ollama_models
from app.core.registry import register

from ._base import SYSTEM, BaseCaptioner, build_prompt

VISION_MODELS = ["llava", "llava:13b", "llava-llama3", "llava-phi3", "bakllava", "moondream", "qwen2.5vl:3b",
                 "qwen2.5vl:7b", "llama3.2-vision", "minicpm-v", "gemma3:4b"]


def _pulled(model: str, models: list[str]) -> bool:
    return model in models or f"{model}:latest" in models


@register("captioner", "ollama", label="Ollama vision (local)", order=1)
class OllamaVision(BaseCaptioner):
    """Describes images with a local vision model served by Ollama (llava by default). Images never leave the machine."""

    default_model = os.environ.get("VISION_MODEL", "llava")

    class Params(BaseModel):
        model: str = Field(os.environ.get("VISION_MODEL", "llava"), description="Ollama vision model tag",
                           json_schema_extra={"examples": VISION_MODELS})
        temperature: float = Field(0.1, ge=0.0, le=1.0)
        max_tokens: int = Field(320, ge=32, le=2048, description="Max words-ish per description")
        timeout_s: int = Field(300, ge=10, le=1800, description="Per-image timeout (CPU-only machines are slow)")

    def available(self):
        try:
            httpx.get(f"{ollama_base()}/api/version", timeout=2).raise_for_status()
        except Exception:
            return False, f"Ollama is not reachable at {ollama_base()}. Start it with `ollama serve`."
        if not _pulled(self.p.model, ollama_models()):
            return False, f"Vision model '{self.p.model}' is not pulled. Run `ollama pull {self.p.model}`."
        return True, ""

    def describe(self, png, ocr_text="", context="", kind="image"):
        body = {
            "model": self.p.model, "stream": False, "keep_alive": "30m",
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": build_prompt(ocr_text, context, kind),
                 "images": [base64.b64encode(png).decode()]},
            ],
            "options": {"temperature": self.p.temperature, "num_predict": self.p.max_tokens},
        }
        r = httpx.post(f"{ollama_base()}/api/chat", json=body, timeout=httpx.Timeout(self.p.timeout_s, connect=5))
        if r.status_code != 200:
            raise RuntimeError(f"Ollama error {r.status_code}: {r.text[:300]}")
        return (r.json().get("message", {}).get("content") or "").strip()
