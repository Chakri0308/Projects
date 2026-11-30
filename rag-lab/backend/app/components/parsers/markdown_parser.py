"""Markdown → Document, including images.

Images (``![alt](src)`` and ``<img src=...>``) are turned into text with OCR + a vision model (see
``app.core.visual``) and the description is inserted right after the image. Sources that can be loaded:

* ``data:image/...;base64,...`` URIs embedded in the file (the URI is shortened in the document text),
* relative paths, when the guide is uploaded as a ``.zip`` together with its images (``markdown_bundle``).

Remote ``http(s)`` images are never fetched; their alt text stays in the text as written.
Without any loadable image the document text is the original source, so chunk offsets map 1:1 to the file.
"""
from __future__ import annotations

import base64
import posixpath
import re
import zipfile
from io import BytesIO
from typing import Optional
from urllib.parse import unquote

from markdown_it import MarkdownIt

from app.core.registry import Component, register
from app.core.types import Block, Document
from app.core.visual import VisualProcessor, to_png

IMG_MD = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"'\n]*[\"'])?\s*\)")
IMG_HTML = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)
ALT_HTML = re.compile(r"\balt\s*=\s*[\"']([^\"']*)[\"']", re.I)
HEADING = re.compile(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")


def _blocks(text: str) -> list[Block]:
    lines = text.split("\n")
    line_starts = [0]
    for ln in lines:
        line_starts.append(line_starts[-1] + len(ln) + 1)

    def off(line_idx: int) -> int:
        return min(line_starts[min(line_idx, len(line_starts) - 1)], len(text))

    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(text)
    blocks: list[Block] = []
    path: list[tuple[int, str]] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.type == "heading_open" and t.map:
            level = int(t.tag[1])
            title = tokens[i + 1].content.strip() if i + 1 < len(tokens) else ""
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, title))
            s, e = off(t.map[0]), off(t.map[1])
            blocks.append(Block(kind="heading", start=s, end=e - 1 if e > s else e, level=level,
                                heading_path=[p[1] for p in path]))
            i += 3
            continue
        # top-level block containers only (nesting level 0)
        if t.map and t.nesting >= 0 and t.level == 0 and t.type not in ("heading_open",):
            kind = {
                "paragraph_open": "paragraph", "bullet_list_open": "list", "ordered_list_open": "list",
                "fence": "code", "code_block": "code", "table_open": "table",
                "blockquote_open": "quote", "hr": "other", "html_block": "other",
            }.get(t.type, "other")
            s, e = off(t.map[0]), off(t.map[1])
            e = max(s, e - 1)
            if text[s:e].strip():
                blocks.append(Block(kind=kind, start=s, end=e, heading_path=[p[1] for p in path]))
        i += 1
    blocks.sort(key=lambda b: b.start)
    return blocks


def _heading_path_at(headings: list[tuple[int, int, str]], pos: int) -> list[str]:
    path: list[tuple[int, str]] = []
    for off, level, title in headings:
        if off >= pos:
            break
        while path and path[-1][0] >= level:
            path.pop()
        path.append((level, title))
    return [t for _, t in path]


@register("parser", "markdown", label="Markdown (markdown-it)", order=1)
class MarkdownParser(Component):
    """Parses Markdown with markdown-it-py and keeps the heading hierarchy. Embedded and bundled images are described with OCR + a vision model."""

    extensions = (".md", ".markdown", ".txt")
    visual_aware = True
    version = 2

    def parse(self, data: bytes, name: str, doc_id: str, visual: Optional[VisualProcessor] = None,
              resources: Optional[dict[str, bytes]] = None, base_dir: str = "") -> Document:
        text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        vp = visual or VisualProcessor(doc_id)
        text, figures = self._with_figures(text, vp, resources, base_dir)
        blocks = _blocks(text)
        for fs, fe, asset, src in figures:  # mark the inserted description paragraphs as image blocks
            for b in blocks:
                if b.start < fe and b.end > fs and b.kind in ("paragraph", "other"):
                    b.kind, b.asset, b.source = "image", asset, src
        return Document(id=doc_id, name=name, kind="md", text=text, blocks=blocks, pages=0)

    # ------------------------------------------------------------------ images
    def _load(self, src: str, resources: Optional[dict[str, bytes]], base_dir: str) -> Optional[bytes]:
        if src.startswith("data:image"):
            head, _, payload = src.partition(",")
            if ";base64" not in head:
                return None
            try:
                return base64.b64decode(payload + "=" * (-len(payload) % 4))
            except ValueError:
                return None
        if resources is None or re.match(r"^[a-z][a-z0-9+.-]*://", src, re.I):
            return None
        rel = unquote(src.split("#")[0].split("?")[0]).lstrip("/")
        for cand in (posixpath.normpath(posixpath.join(base_dir, rel)), posixpath.normpath(rel)):
            if cand in resources:
                return resources[cand]
        return None

    def _with_figures(self, text: str, vp: VisualProcessor, resources, base_dir):
        matches = sorted([(m.start(), m.end(), m.group(1), m.group(2)) for m in IMG_MD.finditer(text)] +
                         [(m.start(), m.end(), (ALT_HTML.search(m.group(0)) or [None, ""])[1], m.group(1))
                          for m in IMG_HTML.finditer(text)])
        if not matches:
            return text, []
        headings = [(m.start(), len(m.group(1)), m.group(2).strip()) for m in HEADING.finditer(text)]
        loaded = []
        missing = 0
        for s, e, alt, src in matches:
            raw = self._load(src, resources, base_dir)
            if raw is None:
                missing += 1
                continue
            try:
                loaded.append((s, e, alt, src, to_png(raw)))
            except Exception:  # noqa: BLE001
                missing += 1
        if missing:
            vp._note(f"{missing} image(s) could not be loaded (remote URLs are not fetched; upload a .zip with the "
                     "Markdown file and its images to include local ones)")
        if not loaded:
            return text, []
        vp.plan(len(loaded))
        out: list[str] = []
        figures = []
        cur = 0
        pos = 0
        for n, (s, e, alt, src, png) in enumerate(loaded, start=1):
            original = text[s:e]
            if src.startswith("data:"):  # keep the document readable: drop the base64 payload
                original = original.replace(src, f"embedded-image-{n}")
            chunk = text[cur:s] + original
            out.append(chunk)
            pos += len(chunk)
            ftxt, asset = vp.figure(png, kind="image", heading_path=_heading_path_at(headings, s), alt=alt)
            src_kind = "vision" if "\nDescription: " in ftxt else "ocr"
            piece = "\n\n" + ftxt + "\n\n"
            figures.append((pos + 2, pos + 2 + len(ftxt), asset, src_kind))
            out.append(piece)
            pos += len(piece)
            cur = e
        out.append(text[cur:])
        return "".join(out), figures


@register("parser", "markdown_bundle", label="Markdown + images (.zip)", order=3)
class MarkdownBundleParser(Component):
    """A .zip with a Markdown guide and the images it references. The images are described with OCR + a vision model."""

    extensions = (".zip",)
    visual_aware = True
    MAX_BYTES = 300 * 1024 * 1024
    MAX_FILES = 5000

    def parse(self, data: bytes, name: str, doc_id: str, visual: Optional[VisualProcessor] = None) -> Document:
        try:
            zf = zipfile.ZipFile(BytesIO(data))
        except zipfile.BadZipFile as e:
            raise ValueError("Not a valid .zip file") from e
        infos = [i for i in zf.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")]
        if len(infos) > self.MAX_FILES or sum(i.file_size for i in infos) > self.MAX_BYTES:
            raise ValueError("The .zip is too large (max 300 MB uncompressed, 5000 files)")
        mds = [i for i in infos if i.filename.lower().endswith((".md", ".markdown"))]
        if not mds:
            raise ValueError("The .zip has no Markdown (.md) file")

        def rank(i):
            base = posixpath.basename(i.filename).lower()
            return (i.filename.count("/"), base not in ("index.md", "readme.md", "guide.md"), -i.file_size)

        main = sorted(mds, key=rank)[0]
        resources = {posixpath.normpath(i.filename): zf.read(i) for i in infos
                     if i.filename.lower().endswith(IMAGE_EXT)}
        doc = MarkdownParser(MarkdownParser.Params()).parse(
            zf.read(main), name, doc_id, visual=visual, resources=resources,
            base_dir=posixpath.dirname(main.filename))
        doc.meta["bundle_main"] = main.filename
        return doc
