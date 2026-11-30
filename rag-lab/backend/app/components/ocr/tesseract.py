import csv
import io
import shutil
import subprocess

from pydantic import BaseModel, Field

from app.core.registry import register

from ._base import BaseOCR, OcrLine


@register("ocr", "tesseract", label="Tesseract (system install)", order=2)
class TesseractOcr(BaseOCR):
    """The Tesseract command-line tool (brew install tesseract / apt install tesseract-ocr). Many languages."""

    class Params(BaseModel):
        lang: str = Field("eng", description="Tesseract language code(s), e.g. eng or eng+deu")
        min_confidence: float = Field(0.5, ge=0.0, le=1.0, description="Drop words the engine is less sure about")

    def available(self):
        if not shutil.which("tesseract"):
            return False, "tesseract is not installed. On macOS: `brew install tesseract`."
        return True, ""

    def read(self, png):
        proc = subprocess.run(["tesseract", "stdin", "stdout", "-l", self.p.lang, "tsv"], input=png,
                              capture_output=True, timeout=120, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"tesseract failed: {proc.stderr.decode(errors='replace')[:200]}")
        # word rows -> lines keyed by (block, paragraph, line)
        lines: dict[tuple, list[dict]] = {}
        for row in csv.DictReader(io.StringIO(proc.stdout.decode("utf-8", errors="replace")), delimiter="\t",
                                  quoting=csv.QUOTE_NONE):
            try:
                conf = float(row.get("conf") or -1) / 100
            except ValueError:
                continue
            if row.get("level") != "5" or conf < self.p.min_confidence or not (row.get("text") or "").strip():
                continue
            lines.setdefault((row["block_num"], row["par_num"], row["line_num"]), []).append(row)
        out = []
        for words in lines.values():
            x0 = min(int(w["left"]) for w in words)
            y0 = min(int(w["top"]) for w in words)
            x1 = max(int(w["left"]) + int(w["width"]) for w in words)
            y1 = max(int(w["top"]) + int(w["height"]) for w in words)
            conf = sum(float(w["conf"]) for w in words) / len(words) / 100
            out.append(OcrLine(" ".join(w["text"] for w in words), x0, y0, x1, y1, conf))
        return out
