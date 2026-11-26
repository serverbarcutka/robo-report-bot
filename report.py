"""Сборка отчёта на ОДНУ страницу A4: заголовок, текст, фото сеткой. Выход: PDF и DOCX."""
import io
import math
import os
from dataclasses import dataclass, field

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt, RGBColor
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = A4
MARGIN = 15 * mm
GAP = 4 * mm
MIN_PHOTO_H = 40 * mm
MAX_PHOTO_H = 120 * mm
LEAD = 1.25
FONT_SIZES = [12, 11, 10.5, 10, 9.5, 9, 8.5, 8, 7.5, 7]

_REG = ["fonts/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf"]
_BOLD = ["fonts/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]
FONT, BOLD = "RB", "RB-Bold"
_fonts_ready = False


def _find(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return None


def _ensure_fonts():
    global _fonts_ready
    if _fonts_ready:
        return
    reg, bold = _find(_REG), _find(_BOLD)
    if not reg:
        raise RuntimeError("Не найден шрифт с кириллицей. Положи DejaVuSans.ttf в папку fonts/")
    pdfmetrics.registerFont(TTFont(FONT, reg))
    pdfmetrics.registerFont(TTFont(BOLD, bold or reg))
    _fonts_ready = True


_VOWELS = set("аеёиоуыэюяАЕЁИОУЫЭЮЯaeiouyAEIOUY")


def _split_long_word(word, font, size, width):
    """Слово шире целой строки: переносим по слогам с дефисом (или посимвольно)."""
    parts = []
    while stringWidth(word, font, size) > width and len(word) > 1:
        k = len(word)
        while k > 1 and stringWidth(word[:k] + "-", font, size) > width:
            k -= 1
        cut = None
        for i in range(k, 1, -1):
            if len(word) - i >= 2 and word[i - 1] in _VOWELS and word[i] not in "ьъйЬЪЙ":
                cut = i
                break
        if cut is None:
            cut = max(k, 1)
        parts.append(word[:cut] + "-")
        word = word[cut:]
    parts.append(word)
    return parts


def wrap(text, font, size, width):
    """Перенос по словам: слово, не поместившееся в строку, целиком уходит на следующую."""
    lines = []
    for para in str(text).split("\n"):
        if not para.strip():
            lines.append("")
            continue
        cur = ""
        for word in para.split():
            cand = word if not cur else cur + " " + word
            if stringWidth(cand, font, size) <= width:
                cur = cand
                continue
            if cur:
                lines.append(cur)
                cur = ""
            if stringWidth(word, font, size) <= width:
                cur = word
            else:
                parts = _split_long_word(word, font, size, width)
                lines.extend(parts[:-1])
                cur = parts[-1]
        if cur:
            lines.append(cur)
    return lines


@dataclass
class Report:
    title: str
    body: str = ""
    author: str = ""
    team: str = ""
    date: str = ""
    photos: list = field(default_factory=list)  # JPEG-байты

    @property
    def meta(self):
        return " · ".join(x for x in (self.team, self.author, self.date) if x)


@dataclass
class Layout:
    font: float
    body: str
    lines: list
    title_lines: list
    meta_lines: list
    cols: int
    box_w: float
    box_h: float
    sizes: list  # (w, h) в pt для каждого фото


def _photo_layout(img_sizes, avail_h, max_cols=4):
    """Подбирает число колонок, при котором фото получаются самыми крупными."""
    n = len(img_sizes)
    content_w = PAGE_W - 2 * MARGIN
    best = None
    for cols in range(1, min(max_cols, n) + 1):
        rows = math.ceil(n / cols)
        box_w = (content_w - GAP * (cols - 1)) / cols
        box_h = min((avail_h - GAP * (rows - 1)) / rows, MAX_PHOTO_H)
        if box_h <= 0:
            continue
        sizes = []
        for w, h in img_sizes:
            s = min(box_w / w, box_h / h)
            sizes.append((w * s, h * s))
        score = sum(w * h for w, h in sizes)
        if best is None or score > best[0]:
            best = (score, cols, box_w, box_h, sizes)
    return best


def compute_layout(r: Report) -> Layout:
    _ensure_fonts()
    content_w = PAGE_W - 2 * MARGIN
    content_h = PAGE_H - 2 * MARGIN - 4 * mm  # запас снизу
    title_lines = wrap(r.title, BOLD, 16, content_w)
    meta_lines = wrap(r.meta, FONT, 9, content_w) if r.meta else []
    header_h = len(title_lines) * 20 + len(meta_lines) * 11 + 3 + 10
    avail = content_h - header_h
    img_sizes = [Image.open(io.BytesIO(p)).size for p in r.photos]
    n = len(img_sizes)

    for font in FONT_SIZES:
        lines = wrap(r.body, FONT, font, content_w) if r.body else []
        text_h = len(lines) * font * LEAD + (GAP if lines else 0)
        if n == 0:
            if text_h <= avail:
                return Layout(font, r.body, lines, title_lines, meta_lines, 1, content_w, 0, [])
            continue
        pl = _photo_layout(img_sizes, avail - text_h)
        if pl and pl[3] >= MIN_PHOTO_H:
            return Layout(font, r.body, lines, title_lines, meta_lines, pl[1], pl[2], pl[3], pl[4])

    # Не влезло даже на мелком шрифте: режем текст, чтобы осталось место фото
    font = FONT_SIZES[-1]
    body = r.body
    reserve = MIN_PHOTO_H + GAP if n else 0
    while True:
        lines = wrap(body, FONT, font, content_w) if body else []
        if len(lines) * font * LEAD + GAP <= avail - reserve or len(body) < 20:
            break
        body = body[: int(len(body) * 0.9)].rstrip() + "…"
    text_h = len(lines) * font * LEAD + (GAP if lines else 0)
    if n == 0:
        return Layout(font, body, lines, title_lines, meta_lines, 1, content_w, 0, [])
    pl = _photo_layout(img_sizes, avail - text_h, max_cols=5)
    return Layout(font, body, lines, title_lines, meta_lines, pl[1], pl[2], pl[3], pl[4])


def build_pdf(r: Report, L: Layout) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setTitle(r.title)
    y = PAGE_H - MARGIN

    c.setFont(BOLD, 16)
    for line in L.title_lines:
        y -= 16
        c.drawString(MARGIN, y, line)
        y -= 4
    c.setFont(FONT, 9)
    c.setFillGray(0.4)
    for line in L.meta_lines:
        y -= 11
        c.drawString(MARGIN, y, line)
    c.setFillGray(0)
    y -= 8
    c.setLineWidth(0.6)
    c.line(MARGIN, y, PAGE_W - MARGIN, y)
    y -= 5

    c.setFont(FONT, L.font)
    for line in L.lines:
        y -= L.font * LEAD
        c.drawString(MARGIN, y, line)
    if L.lines:
        y -= GAP

    for i, (photo, (w, h)) in enumerate(zip(r.photos, L.sizes)):
        row, col = divmod(i, L.cols)
        top = y - row * (L.box_h + GAP)
        x = MARGIN + col * (L.box_w + GAP) + (L.box_w - w) / 2
        c.drawImage(ImageReader(io.BytesIO(photo)), x, top - (L.box_h + h) / 2, w, h)

    c.showPage()
    c.save()
    return buf.getvalue()


def build_docx(r: Report, L: Layout) -> bytes:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Mm(15)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(L.font)

    p = doc.add_paragraph()
    run = p.add_run(r.title)
    run.bold = True
    run.font.size = Pt(16)
    p.paragraph_format.space_after = Pt(2)

    p = doc.add_paragraph()
    if r.meta:
        run = p.add_run(r.meta)
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    p.paragraph_format.space_after = Pt(8)

    for line in L.body.split("\n"):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = Pt(L.font * LEAD)
        if line.strip():
            p.add_run(line).font.size = Pt(L.font)

    if r.photos:
        gap = doc.add_paragraph()
        gap.paragraph_format.space_after = Pt(0)
        gap.paragraph_format.line_spacing = Pt(GAP)
        rows = math.ceil(len(r.photos) / L.cols)
        table = doc.add_table(rows=rows, cols=L.cols)
        table.autofit = False
        for i, (photo, (w, h)) in enumerate(zip(r.photos, L.sizes)):
            row, col = divmod(i, L.cols)
            cell = table.cell(row, col)
            cell.width = Pt(L.box_w)
            para = cell.paragraphs[0]
            para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            para.paragraph_format.space_after = Pt(0)
            para.add_run().add_picture(io.BytesIO(photo), width=Pt(w * 0.94))

    tail = doc.add_paragraph()  # Word требует абзац после таблицы
    tail.paragraph_format.space_after = Pt(0)
    tail.paragraph_format.line_spacing = Pt(1)
    tail.add_run().font.size = Pt(1)

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def build_both(r: Report):
    L = compute_layout(r)
    return build_pdf(r, L), build_docx(r, L), L.body
