"""Build a test PDF: headings + text, a table, an image with text in it, a vector diagram, and a scanned page."""
import sys

import fitz


def text_png(lines, w=520, h=200, bg=(1, 1, 1), color=(0, 0, 0), size=22):
    d = fitz.open()
    pg = d.new_page(width=w, height=h)
    pg.draw_rect(pg.rect, color=bg, fill=bg)
    y = 40
    for ln in lines:
        pg.insert_text((24, y), ln, fontsize=size, color=color)
        y += size * 1.6
    return pg.get_pixmap(dpi=144, alpha=False).tobytes("png")


def scan_page():
    """A scanned page: big heading + body lines, as one picture."""
    d = fitz.open()
    pg = d.new_page(width=595, height=420)
    pg.insert_text((40, 60), "4. Dates", fontsize=30)
    y = 120
    for ln in ["Write dates as 3 March 2025.", "Never use 03/03/25 in body text.", "Spell out the month in full."]:
        pg.insert_text((40, y), ln, fontsize=16)
        y += 26
    return pg.get_pixmap(dpi=150, alpha=False).tobytes("png")


def build_pdf(path=None) -> bytes:
    pdf = fitz.open()
    p = pdf.new_page()
    p.insert_text((72, 72), "Acme Brand Guide", fontsize=24)
    p.insert_text((72, 110), "1. Buttons", fontsize=16)
    p.insert_text((72, 135), "Buttons use sentence case and a single verb.", fontsize=11)
    # screenshot-like image containing a rule (only visible as pixels)
    png = text_png(["DON'T: Click Here To Submit", "DO: Submit form"], bg=(0.95, 0.95, 1))
    p.insert_image(fitz.Rect(72, 150, 432, 288), stream=png)
    p.insert_text((72, 320), "2. Colour palette", fontsize=16)
    # table drawn with lines + text
    rows = [["Name", "Hex", "Use"], ["Ocean", "#255BE3", "Primary buttons"], ["Navy", "#0F1632", "Body text"]]
    x0, y0, cw, rh = 72, 340, 140, 22
    for i, row in enumerate(rows):
        for j, cell in enumerate(row):
            r = fitz.Rect(x0 + j * cw, y0 + i * rh, x0 + (j + 1) * cw, y0 + (i + 1) * rh)
            p.draw_rect(r, color=(0, 0, 0), width=0.7)
            p.insert_text((r.x0 + 4, r.y1 - 7), cell, fontsize=10)
    p.insert_text((72, 440), "3. Review workflow", fontsize=16)
    # vector diagram: 3 boxes + arrows
    for k, lab in enumerate(["Draft", "Review", "Publish"]):
        r = fitz.Rect(72 + k * 150, 460, 72 + k * 150 + 110, 510)
        p.draw_rect(r, color=(0.1, 0.3, 0.8), fill=(0.85, 0.9, 1), width=1.2)
        p.insert_text((r.x0 + 20, r.y0 + 30), lab, fontsize=12)
        if k < 2:
            p.draw_line((r.x1, 485), (r.x1 + 40, 485), color=(0, 0, 0), width=1.5)
            p.draw_line((r.x1 + 32, 480), (r.x1 + 40, 485), color=(0, 0, 0), width=1.5)
            p.draw_line((r.x1 + 32, 490), (r.x1 + 40, 485), color=(0, 0, 0), width=1.5)
    p.insert_text((72, 540), "Every page goes through review before it is published.", fontsize=11)
    # page 2: scanned page (only an image, no text layer)
    p2 = pdf.new_page()
    scan = scan_page()
    p2.insert_image(fitz.Rect(0, 0, 595, 400), stream=scan)
    if path:
        pdf.save(path)
    return pdf.tobytes()


if __name__ == "__main__":  # pragma: no cover
    build_pdf(sys.argv[1])
