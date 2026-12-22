# PDF report of an analysis.
"""PDF report of a finished analysis (comparison, conclusions, offer and confirmed profile).

It copies the look of the web app in a light version: white page with the network of "neurons",
the light blue strip, translucent cards, pills and two-sided requirement cards. MuPDF lays out
the text only; every shape is drawn here, underneath the text.

This layer does not import anything from FastAPI and does not call the LLM. The report is built
in memory and nothing is stored.

Every text that reaches this module is untrusted data: it is cleaned and HTML-escaped before it
is laid out (see _text).
"""
import html
import io
import json
import random
import re
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

import pymupdf

from app.schemas import OfferRequirement, Profile

# Single source of the closing texts: the front end reads the same file.
CONCLUSIONS_PATH = Path(__file__).resolve().parents[2] / "static" / "scoring.json"

MAX_PROFILE_CHARS = 60_000  # titles + details drawn in the report; the rest is cut with a notice
MAX_PAGES = 100             # guard: the layout loop must always end
WORD_CHUNK_CHARS = 20       # longer words get invisible break points, or MuPDF drops the overflow
MIN_SPLIT_SPACE = 100       # running text only starts if at least this much of the page is left

PROFILE_CUT_NOTICE = "El perfil era demasiado largo: aquí solo aparece la primera parte."
NO_EVIDENCE_TEXT = "Nada en tu perfil lo respalda."

_SECTION_TITLES = {
    "experience": "Experiencia",
    "education": "Formación",
    "courses": "Cursos",
    "skills": "Skills",
    "languages": "Idiomas",
    "achievements": "Logros",
}
_STATUS = {"OK": ("Cumple", "ok"), "Partial": ("Parcial", "partial"), "KO": ("No cumple", "ko")}

# Page geometry, in points (A4).
PAGE = pymupdf.paper_rect("a4")
STRIP_HEIGHT = 44                         # light blue band at the top of every page
CARD_X0, CARD_X1 = 40, PAGE.width - 40    # section cards
PAD = 18                                  # inside a section card
X0, X1 = CARD_X0 + PAD, CARD_X1 - PAD     # content
TOP = STRIP_HEIGHT + 20
BOTTOM = PAGE.height - 34
SECTION_GAP = 14
BOX_HEIGHT_LIMIT = BOTTOM - TOP - 2 * PAD - 60  # a taller box cannot be kept whole on a page


def _rgb(value: str) -> tuple[float, float, float]:
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))


# Light version of the colors of static/style.css.
TEXT, MUTED, BORDER = "#1a2233", "#5b6880", "#c3d3f2"
PRIMARY, PRIMARY_DARK, PANEL, WHITE = "#4f8bff", "#1e40af", "#f3f7fe", "#ffffff"
NODE = "#5f97f5"
_TONES = {  # css class: (tone, background, text)
    "ok": ("#1f9d63", "#e3f6ec", "#14603e"),
    "partial": ("#d99a1c", "#fdf2d8", "#7a5000"),
    "ko": ("#d9483e", "#fde8e6", "#95271e"),
}
_TIER_COLORS = {"low": "#d9483e", "mid-low": "#d99a1c", "mid-high": PRIMARY, "high": "#1f9d63"}

_CSS = f"""
body {{ font-family: sans-serif; font-size: 10pt; line-height: 1.4; color: {TEXT}; margin: 0; }}
h2 {{ font-size: 14pt; margin: 0; }}
h3 {{ font-size: 11pt; margin: 0; }}
p {{ margin: 0 0 6px 0; }}
ul {{ margin: 0 0 6px 0; }}
.muted {{ color: {MUTED}; }}
.small {{ font-size: 9pt; }}
.center {{ text-align: center; }}
.score {{ font-size: 34pt; font-weight: bold; line-height: 1.1; margin: 0; }}
.ok {{ color: {_TONES["ok"][2]}; }}
.partial {{ color: {_TONES["partial"][2]}; }}
.ko {{ color: {_TONES["ko"][2]}; }}
"""

# Skin tones, variation selectors and the keycap mark: the PDF fonts draw them as empty boxes.
_EMOJI_MODIFIERS = re.compile("[\U0001F3FB-\U0001F3FF\uFE00-\uFE0F\u20E3]")
_LONG_CHUNK = re.compile(r"\S{%d}(?=\S)" % WORD_CHUNK_CHARS)
_BULLET = re.compile(r"^\s*[-•*·]\s+")

# MuPDF does not support being used from several threads at once, and endpoints run in a pool.
_render_lock = threading.Lock()


class ReportError(Exception):
    """The report could not be laid out."""


def _clean(text: str) -> str:
    """Remove what the PDF cannot draw: control, format (zero width, bidi), surrogate and
    unassigned characters, and emoji modifiers. Line breaks are kept."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = _EMOJI_MODIFIERS.sub("", text)
    return "".join(c for c in text if c == "\n" or not unicodedata.category(c).startswith("C"))


def _text(value: str) -> str:
    """Untrusted text ready to go inside the HTML of the report."""
    breakable = _LONG_CHUNK.sub("\\g<0>\u200b", _clean(value))
    return html.escape(breakable).replace("\n", "<br/>")


def conclusion_for(score: int) -> dict:
    """The closing text of the score range (same choice as the front end)."""
    tiers = json.loads(CONCLUSIONS_PATH.read_text(encoding="utf-8"))
    return next((tier for tier in tiers if score <= tier["max"]), tiers[-1])


def _offer_html(offer: str) -> str:
    """The offer as pasted, keeping its paragraphs and turning dashed lines into lists."""
    parts: list[str] = []
    lines: list[str] = []
    bullets: list[str] = []

    def flush_lines():
        if lines:
            parts.append(f"<p>{'<br/>'.join(lines)}</p>")
            lines.clear()

    def flush_bullets():
        if bullets:
            parts.append(f"<ul>{''.join(bullets)}</ul>")
            bullets.clear()

    for line in _clean(offer).split("\n"):
        line = line.strip()
        if not line:
            flush_lines()
            flush_bullets()
        elif _BULLET.match(line):
            flush_lines()
            bullets.append(f"<li>{_text(_BULLET.sub('', line))}</li>")
        else:
            flush_bullets()
            lines.append(_text(line))
    flush_lines()
    flush_bullets()
    return "".join(parts)


def _profile_within_limit(profile: Profile) -> tuple[list, bool]:
    """(title, entries) of every section that fits in MAX_PROFILE_CHARS, and whether it was cut."""
    sections = []
    remaining = MAX_PROFILE_CHARS
    for key, title in _SECTION_TITLES.items():
        entries = []
        cut = False
        for entry in getattr(profile, key):
            size = len(entry.title) + len(entry.detail)
            if size > remaining:
                cut = True
                break
            remaining -= size
            entries.append(entry)
        if entries:
            sections.append((key, title, entries))
        if cut:
            return sections, True
    return sections, False


def _status_counts(requirements: list[OfferRequirement]) -> dict[str, int]:
    return {status: sum(r.status == status for r in requirements) for status in _STATUS}


def _bar_widths(counts: dict[str, int]) -> list[float]:
    """Width of each status bar as a fraction of the largest count."""
    largest = max(*counts.values(), 1)
    return [counts[status] / largest for status in _STATUS]


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------
def _box(shape, rect, fill=None, border=None, radius=8, opacity=1.0, width=0.8):
    rect = pymupdf.Rect(rect)
    shorter = min(rect.width, rect.height)
    if shorter <= 0:
        return
    shape.draw_rect(rect, radius=min(radius / shorter, 0.5) if radius else None)
    shape.finish(
        fill=_rgb(fill) if fill else None,
        color=_rgb(border) if border else None,
        width=width if border else 0,
        fill_opacity=opacity,
    )


def _network() -> tuple[list, list]:
    """The "neurons" of the web background, frozen. Seeded: the same on every page and report."""
    rng = random.Random(7)
    columns, rows = 6, 8  # one node per cell, so the margins are never left empty
    nodes = [
        ((c + rng.random()) * PAGE.width / columns, (r + rng.random()) * PAGE.height / rows, 1.3 + rng.random() * 1.3)
        for r in range(rows)
        for c in range(columns)
    ]
    link = 140
    links = []
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            distance = ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
            if distance < link:
                links.append((a[:2], b[:2], 0.6 * (1 - distance / link)))
    return nodes, links


def _draw_background(shape):
    nodes, links = _network()
    for start, end, alpha in links:
        shape.draw_line(start, end)
        shape.finish(color=_rgb(NODE), width=0.8, stroke_opacity=alpha, closePath=False)
    for x, y, radius in nodes:
        for size, alpha in ((radius * 2.6, 0.16), (radius, 0.85)):  # soft glow, then the node
            shape.draw_circle((x, y), size)
            shape.finish(color=None, fill=_rgb(NODE), width=0, fill_opacity=alpha)

    # Light blue strip: the gradient of the web header, in thin slices.
    stops = [(0.0, _rgb("#d6e8ff")), (0.55, _rgb("#a9ceff")), (1.0, _rgb("#84bbff"))]
    slices = 80
    step = PAGE.width / slices
    for i in range(slices):
        t = i / (slices - 1)
        (a, low), (b, high) = (stops[0], stops[1]) if t <= 0.55 else (stops[1], stops[2])
        color = tuple(l + (h - l) * (t - a) / (b - a) for l, h in zip(low, high))
        shape.draw_rect(pymupdf.Rect(i * step, 0, min((i + 1) * step + 0.5, PAGE.width), STRIP_HEIGHT))
        shape.finish(color=None, fill=color, width=0)


def _draw_strip_text(page):
    title = "ANÁLISIS DE CANDIDATURAS LABORALES CON INTELIGENCIA ARTIFICIAL"
    size = 8.5
    width = pymupdf.get_text_length(title, fontname="hebo", fontsize=size)
    logo = 22
    left = (PAGE.width - width - logo - 10) / 2
    top = (STRIP_HEIGHT - logo) / 2

    def point(x, y):  # viewBox 40x40 of the logo in index.html
        return (left + x * logo / 40, top + y * logo / 40)

    nodes = [(12, 13), (28, 11), (17, 28), (30, 27)]
    shape = page.new_shape()
    for i, j in ((0, 1), (0, 2), (1, 2), (1, 3), (2, 3)):
        shape.draw_line(point(*nodes[i]), point(*nodes[j]))
    shape.finish(color=_rgb(PRIMARY_DARK), width=1.2, closePath=False)
    for node in nodes:
        shape.draw_circle(point(*node), 3.6 * logo / 40)
    shape.finish(color=None, fill=_rgb(PRIMARY_DARK), width=0)
    shape.commit()
    page.insert_text(
        (left + logo + 10, STRIP_HEIGHT / 2 + size * 0.36), title,
        fontname="hebo", fontsize=size, color=_rgb(PRIMARY_DARK),
    )


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------
class _Layout:
    """Places blocks one below the other, page after page.

    Text goes through a MuPDF Story (one per block). Shapes are only recorded, and drawn at the
    end underneath the text: section cards first, then the boxes inside them.
    """

    def __init__(self):
        self.buffer = io.BytesIO()
        self.writer = pymupdf.DocumentWriter(self.buffer)
        self.cards: list[list] = [[]]
        self.boxes: list[list] = [[]]
        self.labels: list[list] = [[]]
        self.device = self.writer.begin_page(PAGE)
        self.y = TOP
        self.card_top = None  # top of the open section card on the current page

    # -- pages and section cards ------------------------------------------
    def _close_card(self, bottom):
        rect = (CARD_X0, self.card_top, CARD_X1, bottom)
        self.cards[-1].append(lambda sh: _box(sh, rect, WHITE, BORDER, radius=16, opacity=0.8))

    def new_page(self):
        if len(self.cards) == MAX_PAGES:
            raise ReportError("El informe es demasiado largo.")
        if self.card_top is not None:
            self._close_card(min(self.y + PAD, BOTTOM + PAD / 2))
        self.writer.end_page()
        self.device = self.writer.begin_page(PAGE)
        for layer in (self.cards, self.boxes, self.labels):
            layer.append([])
        self.y = TOP
        if self.card_top is not None:
            self.card_top = TOP
            self.y += PAD

    @contextmanager
    def section(self, first_block_height: float):
        """A translucent card around everything placed inside it."""
        if self.y + first_block_height + 2 * PAD > BOTTOM:
            self.new_page()
        self.card_top = self.y
        self.y += PAD
        yield
        self._close_card(self.y + PAD)
        self.y += PAD + SECTION_GAP
        self.card_top = None

    def ensure(self, height: float):
        if self.y + height > BOTTOM:
            self.new_page()

    # -- text --------------------------------------------------------------
    def height(self, body: str, width: float) -> float:
        story = pymupdf.Story(body, user_css=_CSS)
        _, filled = story.place(pymupdf.Rect(0, 0, width, 100_000))
        return filled[3]

    def put(self, body: str, x0: float, x1: float, y: float):
        """Draw a block already measured, at a fixed position."""
        story = pymupdf.Story(body, user_css=_CSS)
        story.place(pymupdf.Rect(x0, y, x1, y + self.height(body, x1 - x0) + 40))
        story.draw(self.device)

    def block(self, body: str, x0: float = X0, x1: float = X1, gap: float = 6):
        """A short block kept whole on one page."""
        height = self.height(body, x1 - x0)
        self.ensure(height)
        self.put(body, x0, x1, self.y)
        self.y += height + gap

    def flow(self, body: str, x0: float = X0, x1: float = X1, gap: float = 6):
        """Running text that may continue on the following pages.

        If not even the first line fits, a Story draws nothing else afterwards, so it only
        starts when there is room (MIN_SPLIT_SPACE).
        """
        if BOTTOM - self.y < min(self.height(body, x1 - x0), MIN_SPLIT_SPACE):
            self.new_page()
        story = pymupdf.Story(body, user_css=_CSS)
        more = True
        while more:
            more, filled = story.place(pymupdf.Rect(x0, self.y, x1, BOTTOM))
            story.draw(self.device)
            if more:
                self.y = BOTTOM
                self.new_page()
        self.y = filled[3] + gap

    def tag(self, x: float, y: float, text: str, background: str, color: str) -> float:
        """The small uppercase pill of the requirement cards. Returns its right edge."""
        width = pymupdf.get_text_length(text, fontname="hebo", fontsize=7) + 12
        self.boxes[-1].append(lambda sh: _box(sh, (x, y, x + width, y + 12), background, radius=3))
        self.labels[-1].append(((x + 6, y + 8.6), text, color))
        return x + width

    # -- output ------------------------------------------------------------
    def finish(self) -> bytes:
        self.writer.end_page()
        self.writer.close()
        with pymupdf.open(stream=self.buffer.getvalue(), filetype="pdf") as document:
            for number, page in enumerate(document):
                under = page.new_shape()
                _draw_background(under)
                for draw in [*self.cards[number], *self.boxes[number]]:
                    draw(under)
                under.commit(overlay=False)
                _draw_strip_text(page)
                for point, text, color in self.labels[number]:
                    page.insert_text(point, text, fontname="hebo", fontsize=7, color=_rgb(color))
            document.subset_fonts()  # without it the embedded fonts weigh several MB
            return document.tobytes(garbage=4, deflate=True)


# ---------------------------------------------------------------------------
# Parts of the report
# ---------------------------------------------------------------------------
def _score_part(layout: _Layout, score: int, counts: dict[str, int]):
    layout.block('<div class="center"><h2>Informe de compatibilidad</h2></div>', gap=8)
    layout.block(f'<div class="center"><p class="muted">Compatibilidad</p><p class="score">{score}%</p></div>')

    # Meter.
    meter = (X0, layout.y, X1, layout.y + 9)
    fill = (X0, layout.y, X0 + (X1 - X0) * score / 100, layout.y + 9)
    layout.boxes[-1].append(lambda sh: _box(sh, meter, "#dbe5f8", radius=5))
    if score:
        layout.boxes[-1].append(lambda sh: _box(sh, fill, PRIMARY, radius=5))
    layout.y += 22

    # One pill per status, its width proportional to the largest count.
    for (status, (label, css)), fraction in zip(_STATUS.items(), _bar_widths(counts)):
        layout.ensure(20)
        width = max((X1 - X0) * fraction, 100)  # the text always fits
        rect = (X0, layout.y, X0 + width, layout.y + 17)
        background = _TONES[css][1]
        layout.boxes[-1].append(lambda sh, r=rect, c=background: _box(sh, r, c, radius=9))
        layout.put(f'<p class="small {css}"><b>{label}: {counts[status]}</b></p>', X0 + 10, X1, layout.y + 2)
        layout.y += 21
    layout.y += 8


def _requirement_part(layout: _Layout, requirement: OfferRequirement):
    """Two sides, as in the web: the offer on the left, the CV (colored by status) on the right."""
    label, css = _STATUS[requirement.status]
    tone, background, ink = _TONES[css]
    middle = (X0 + X1) / 2
    left = f"<p><b>“{_text(' '.join(requirement.text.split()))}”</b></p>"
    if requirement.evidence:
        right = f"<p>“{_text(' '.join(requirement.evidence.split()))}”</p>"
    else:
        right = f'<p class="{css}"><i>{NO_EVIDENCE_TEXT}</i></p>'
    left_x = (X0 + 12, middle - 10)
    right_x = (middle + (26 if requirement.evidence else 17), X1 - 10)
    left_height = layout.height(left, left_x[1] - left_x[0])
    right_height = layout.height(right, right_x[1] - right_x[0])
    height = 32 + max(left_height, right_height)

    layout.ensure(height)
    y = layout.y
    card = (X0, y, X1, y + height)

    def draw(shape):
        _box(shape, card, PANEL, radius=9)
        _box(shape, (middle, y, X1, y + height), background, radius=9)
        _box(shape, (middle, y, middle + 12, y + height), background, radius=0)
        _box(shape, (middle, y, middle + 5, y + height), tone, radius=0)
        if requirement.evidence:  # the quote line
            _box(shape, (middle + 17, y + 27, middle + 20, y + 24 + right_height), tone, radius=0)
        _box(shape, card, border=BORDER, radius=9)

    layout.boxes[-1].append(draw)
    layout.tag(X0 + 12, y + 9, "OFERTA", "#dbe5f8", MUTED)
    edge = layout.tag(middle + 17, y + 9, "TU CV", tone, WHITE)
    layout.put(f'<p class="small {css}"><b>{label}</b></p>', edge + 8, X1 - 10, y + 8)
    layout.put(left, *left_x, y + 26)
    layout.put(right, *right_x, y + 26)
    layout.y += height + 8


def _conclusions_part(layout: _Layout, conclusion: dict, counts: dict[str, int], total: int):
    color = _TIER_COLORS.get(conclusion["cls"], PRIMARY)
    paragraphs = "".join(f"<p>{_text(p)}</p>" for p in conclusion["text"])
    body = (
        f"<h3>{_text(conclusion['title'])}</h3>"
        f'<p class="muted small">{counts["OK"]} requisitos cumplidos, {counts["Partial"]} parciales y '
        f'{counts["KO"]} sin cubrir, de {total}.</p>{paragraphs}'
    )
    x0, x1 = X0 + 20, X1 - 14
    height = layout.height(body, x1 - x0) + 16
    layout.ensure(height)
    y = layout.y

    def draw(shape):
        _box(shape, (X0, y, X1, y + height), color, radius=9)  # shows as the thick left border
        _box(shape, (X0 + 6, y, X1, y + height), PANEL, radius=6)
        _box(shape, (X0, y, X1, y + height), border=BORDER, radius=9)

    layout.boxes[-1].append(draw)
    layout.put(body, x0, x1, y + 10)
    layout.y += height + 12
    tips = "".join(f"<li>{_text(tip)}</li>" for tip in conclusion["tips"])
    layout.block(f"<h3>Próximos pasos</h3><ul>{tips}</ul>", gap=0)


def _entry_html(entry) -> str:
    detail = f'<br/><span class="muted small">{_text(entry.detail)}</span>' if entry.detail else ""
    return f"<p><b>{_text(entry.title)}</b>{detail}</p>"


def _entries_part(layout: _Layout, key: str, title: str, entries: list):
    """A profile section: skills as chips in two columns, the rest as one box per entry."""
    heading = f"<h3>{title} ({len(entries)})</h3>"
    chips = key == "skills"
    columns = 2 if chips else 1
    gap = 8
    width = (X1 - X0 - gap * (columns - 1)) / columns
    radius = 12 if chips else 8
    for start in range(0, len(entries), columns):
        bodies = [_entry_html(entry) for entry in entries[start:start + columns]]
        height = max(layout.height(body, width - 20) for body in bodies) + 6
        head = layout.height(heading, X1 - X0) + 6 if start == 0 else 0
        layout.ensure(head + min(height, BOX_HEIGHT_LIMIT - head))  # a heading is never left alone
        if start == 0:
            layout.block(heading)
        if height > BOX_HEIGHT_LIMIT:
            for body in bodies:
                layout.flow(body)
            continue
        layout.ensure(height)
        for column, body in enumerate(bodies):
            x = X0 + column * (width + gap)
            rect = (x, layout.y, x + width, layout.y + height)
            layout.boxes[-1].append(lambda sh, r=rect: _box(sh, r, PANEL, BORDER, radius=radius))
            layout.put(body, x + 10, x + width - 10, layout.y + 5)
        layout.y += height + 6
    layout.y += 6


def _render(offer, profile, requirements, score) -> bytes:
    counts = _status_counts(requirements)
    layout = _Layout()

    with layout.section(first_block_height=200):
        _score_part(layout, score, counts)
        intro = (
            '<h3>Oferta frente a tu CV</h3><p class="muted small">Cada requisito de la oferta, '
            "con la parte de tu perfil que lo respalda.</p>"
        )
        layout.ensure(layout.height(intro, X1 - X0) + 70)
        layout.block(intro)
        for requirement in requirements:
            _requirement_part(layout, requirement)

    with layout.section(first_block_height=330):  # heading + conclusion box
        layout.block("<h2>Conclusiones</h2>", gap=10)
        _conclusions_part(layout, conclusion_for(score), counts, len(requirements))

    with layout.section(first_block_height=130):
        layout.block("<h2>Tu información</h2>", gap=10)
        layout.block("<h3>La oferta</h3>")
        layout.flow(_offer_html(offer), gap=10)
        sections, cut = _profile_within_limit(profile)
        layout.ensure(90)
        layout.block("<h3>Tu CV</h3>", gap=8)
        if not sections:
            layout.block('<p class="muted">Sin entradas.</p>')
        for key, title, entries in sections:
            _entries_part(layout, key, title, entries)
        if cut:
            layout.block(f'<p class="muted"><i>{PROFILE_CUT_NOTICE}</i></p>')

    return layout.finish()


def build_report(
    offer: str,
    profile: Profile,
    requirements: list[OfferRequirement],
    score: int,
) -> bytes:
    """Return the PDF of the report. Raises ReportError if it cannot be built."""
    try:
        with _render_lock:
            return _render(offer, profile, requirements, score)
    except ReportError:
        raise
    except Exception as exc:
        raise ReportError("No se pudo generar el informe.") from exc
