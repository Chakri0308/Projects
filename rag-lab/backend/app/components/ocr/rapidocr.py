import threading

from pydantic import BaseModel, Field

from app.core.registry import register

from ._base import BaseOCR, OcrLine

_engine = None
_lock = threading.Lock()  # creating the engine
_run_lock = threading.Lock()  # one OCR call at a time: the shared ONNX session isn't documented as thread-safe


def _get_engine():
    global _engine
    with _lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR

            _engine = RapidOCR()
        return _engine


@register("ocr", "rapidocr", label="RapidOCR (local, bundled)", order=1)
class RapidOcr(BaseOCR):
    """PaddleOCR models on ONNX Runtime. Installed with pip, models ship inside the package: works offline, no system dependencies."""

    class Params(BaseModel):
        min_confidence: float = Field(0.5, ge=0.0, le=1.0, description="Drop lines the model is less sure about")

    def available(self):
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            return False, "rapidocr_onnxruntime is not installed. Run `pip install rapidocr_onnxruntime`."
        return True, ""

    def read(self, png):
        engine = _get_engine()
        with _run_lock:
            result, _ = engine(png)
        out = []
        for box, text, conf in result or []:
            if float(conf) < self.p.min_confidence or not str(text).strip():
                continue
            xs, ys = [pt[0] for pt in box], [pt[1] for pt in box]
            out.append(OcrLine(str(text), min(xs), min(ys), max(xs), max(ys), float(conf)))
        return out
