import json
import re
import unicodedata

import pymupdf
import pytest

from app.schemas import OfferRequirement, Profile, ProfileEntry
from app.services import report_pdf
from app.services.report_pdf import (
    MAX_PROFILE_CHARS,
    NO_EVIDENCE_TEXT,
    PROFILE_CUT_NOTICE,
    ReportError,
    build_report,
    conclusion_for,
)

OFFER = """Buscamos desarrollador backend.

Requisitos
- Python avanzado
- Docker en producción"""

PROFILE = Profile(
    experience=[ProfileEntry(title="Backend en Acme", detail="APIs con FastAPI durante 3 años")],
    skills=[ProfileEntry(title="Python"), ProfileEntry(title="Git")],
)

REQUIREMENTS = [
    OfferRequirement(text="Experiencia con Python", status="OK", evidence="APIs con FastAPI"),
    OfferRequirement(text="Experiencia con APIs", status="OK", evidence="Backend en Acme"),
    OfferRequirement(text="Control de versiones", status="Partial", evidence="Git"),
    OfferRequirement(text="Docker en producción", status="KO"),
]


def make(offer=OFFER, profile=PROFILE, requirements=REQUIREMENTS, score=63) -> bytes:
    return build_report(offer, profile, requirements, score)


def read(pdf: bytes) -> str:
    """Text of the PDF without the invisible break points and with single spaces.
    NFKC undoes the ligatures of the font ("ﬁ" back to "fi")."""
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        text = "".join(page.get_text() for page in document)
    text = unicodedata.normalize("NFKC", text.replace("\u200b", ""))
    return re.sub(r"\s+", " ", text)


def squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


# ---------------------------------------------------------------------------
# Content of the report
# ---------------------------------------------------------------------------
def test_report_is_a_pdf_with_the_offer_and_the_profile():
    pdf = make()
    assert pdf.startswith(b"%PDF")
    text = read(pdf)
    for expected in (
        "Buscamos desarrollador backend.", "Python avanzado", "Docker en producción",
        "Experiencia", "Backend en Acme", "APIs con FastAPI durante 3 años", "Skills", "Git",
    ):
        assert expected in text


def test_report_has_no_date():
    text = read(make())
    assert "Fecha" not in text
    assert not re.search(r"\d{2}/\d{2}/\d{4}", text)


def test_report_has_score_counts_and_every_requirement():
    text = read(make())
    assert "Compatibilidad 63%" in text
    assert "Cumple: 2" in text
    assert "Parcial: 1" in text
    assert "No cumple: 1" in text
    assert "2 requisitos cumplidos, 1 parciales y 1 sin cubrir, de 4." in text
    for requirement in REQUIREMENTS:
        assert requirement.text in text
    assert "“APIs con FastAPI”" in text
    assert NO_EVIDENCE_TEXT in text


def test_report_sections_are_in_order():
    text = read(make())
    titles = ("Compatibilidad 63%", "Conclusiones", "Tu información", "Buscamos desarrollador", "Backend en Acme (")
    positions = [text.index(t) for t in titles[:4]] + [text.rindex("Backend en Acme")]
    assert positions == sorted(positions)


def test_report_has_the_conclusions_of_its_score():
    text = read(make(score=63))
    tier = conclusion_for(63)
    assert tier["title"] in text
    for paragraph in [*tier["text"], *tier["tips"]]:
        assert squeeze(paragraph) in squeeze(text)
    assert conclusion_for(10)["title"] not in text


@pytest.mark.parametrize(
    "score, cls",
    [(0, "low"), (25, "low"), (26, "mid-low"), (50, "mid-low"),
     (51, "mid-high"), (75, "mid-high"), (76, "high"), (100, "high")],
)
def test_conclusion_ranges(score, cls):
    assert conclusion_for(score)["cls"] == cls


def test_conclusions_file_is_complete():
    tiers = json.loads(report_pdf.CONCLUSIONS_PATH.read_text(encoding="utf-8"))
    assert [tier["max"] for tier in tiers] == [25, 50, 75, 100]
    for tier in tiers:
        assert tier["title"] and tier["text"] and tier["tips"]


def test_bar_widths_are_proportional_to_the_largest_count():
    assert report_pdf._bar_widths({"OK": 4, "Partial": 2, "KO": 0}) == [1, 0.5, 0]


# ---------------------------------------------------------------------------
# hostile or unusual text
# ---------------------------------------------------------------------------
def test_html_is_drawn_as_text():
    hostile = '<h1>HOLA</h1><img src="x"> & </td></table>'
    requirements = [OfferRequirement(text=hostile, status="OK", evidence=hostile)]
    text = read(make(offer=hostile, requirements=requirements))
    assert squeeze(text).count(squeeze(hostile)) == 3


def test_long_words_are_not_lost():
    word = "W" * 300
    profile = Profile(skills=[ProfileEntry(title="M" * 200)])
    requirements = [OfferRequirement(text=word, status="OK", evidence="K" * 500)]
    text = squeeze(read(make(offer=f"{word} FINAL", profile=profile, requirements=requirements)))
    assert text.count("W") == 600
    assert text.count("M") == 200
    assert text.count("K") == 500
    assert "FINAL" in text


def test_control_characters_do_not_cut_the_report():
    dirty = "uno\x00\x07\x1b\u202edos"
    profile = Profile(skills=[ProfileEntry(title=dirty)])
    text = read(make(offer=f"{dirty}\r\ntres", profile=profile))
    assert text.count("unodos") == 2
    assert "tres" in text
    assert "Próximos pasos" in text


def test_lone_surrogate_does_not_break_the_report():
    assert "antesdespués" in read(make(offer="antes\ud800después"))


def test_emojis_are_drawn_without_modifiers():
    pdf = make(offer="Equipo 🚀 con ganas 👍🏽 ❤️")
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        fonts = [font[3] for page in document for font in page.get_fonts()]
    assert any("Emoji" in font for font in fonts)
    assert report_pdf._clean("👍🏽 ❤️ 1️⃣ 👩\u200d💻") == "👍 ❤ 1 👩💻"


# ---------------------------------------------------------------------------
# size limits
# ---------------------------------------------------------------------------
def test_largest_analysis_keeps_everything_up_to_the_end():
    requirements = [
        OfferRequirement(text=f"R{i:02d} " + "palabra " * 36, status="OK", evidence="prueba " * 70)
        for i in range(30)
    ]
    pdf = make(offer="linea de la oferta\n" * 420, requirements=requirements)
    text = read(pdf)
    for i in range(30):
        assert f"R{i:02d}" in text
    assert text.count("palabra") == 30 * 36
    assert text.count("prueba") == 30 * 70
    assert conclusion_for(63)["tips"][-1].split()[-1] in text


def test_fonts_are_subsetted():
    # Chinese and emojis come from large fallback fonts: embedded whole they weigh several MB.
    assert len(make(offer="Equipo 中文 🚀")) < 500_000


def test_very_long_profile_is_cut_with_a_notice():
    entries = [ProfileEntry(title=f"E{i:02d}", detail="x " * 999) for i in range(50)]
    text = read(make(profile=Profile(experience=entries, education=entries)))
    fitting = MAX_PROFILE_CHARS // (len(entries[0].title) + len(entries[0].detail))
    assert f"E{fitting - 1:02d}" in text
    assert f"E{fitting:02d}" not in text
    assert "Formación" not in text
    assert PROFILE_CUT_NOTICE in text
    assert "Próximos pasos" in text


def test_short_profile_has_no_notice():
    assert PROFILE_CUT_NOTICE not in read(make())


def test_too_many_pages_raises(monkeypatch):
    monkeypatch.setattr(report_pdf, "MAX_PAGES", 1)
    with pytest.raises(ReportError):
        make(offer="linea\n\n" * 500)


# ---------------------------------------------------------------------------
# page breaks
# ---------------------------------------------------------------------------
def pages_of(pdf: bytes) -> list[str]:
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        return [unicodedata.normalize("NFKC", page.get_text()) for page in document]


def shifted_requirements(count: int, words: int) -> list[OfferRequirement]:
    """Cards of different heights before the one being checked, to move the page breaks."""
    filler = OfferRequirement(text="relleno " * words, status="KO")
    tall = OfferRequirement(text="largo " * 40, status="OK", evidence="INICIO " + "prueba " * 60 + "CIERRE")
    return [filler] * count + [tall] * 4


def test_a_card_is_never_split_or_lost():
    for count in range(1, 12):
        for words in (1, 20):
            pages = pages_of(make(requirements=shifted_requirements(count, words)))
            assert [t.count("INICIO") for t in pages] == [t.count("CIERRE") for t in pages], (count, words)
            assert sum(t.count("CIERRE") for t in pages) == 4, (count, words)


def test_conclusions_heading_stays_with_its_text_wherever_it_starts():
    tier = conclusion_for(63)
    for count in range(1, 16):
        pages = pages_of(make(requirements=[REQUIREMENTS[0]] * count))
        heading = [i for i, t in enumerate(pages) if "Conclusiones" in t]
        title = [i for i, t in enumerate(pages) if tier["title"] in t]
        assert heading == title and len(heading) == 1, f"{count} requirements"
        assert squeeze(tier["tips"][-1]) in squeeze("".join(pages)), f"{count} requirements"


def test_profile_heading_stays_with_its_first_entry_and_nothing_is_lost():
    profile = Profile(
        experience=[ProfileEntry(title="PRIMERA", detail="detalle " * 60)],
        education=[ProfileEntry(title="SEGUNDA")],
    )
    for lines in range(60):
        offer = "linea de la oferta\n\n" * lines + "fin de la oferta"
        pages = pages_of(make(offer=offer, profile=profile))
        for heading, entry in (("Experiencia (1)", "PRIMERA"), ("Formación (1)", "SEGUNDA")):
            assert [heading in t for t in pages] == [entry in t for t in pages], f"{lines} lines"
            assert sum(entry in t for t in pages) == 1, f"{lines} lines"
        assert "fin de la oferta" in "".join(pages), f"{lines} lines"


@pytest.mark.parametrize("space", [1, 10, 30, 60, 99])
def test_running_text_is_not_lost_when_it_starts_at_the_end_of_a_page(space):
    """MuPDF draws nothing else of a text that starts where not even its first line fits."""
    layout = report_pdf._Layout()
    layout.y = report_pdf.BOTTOM - space
    layout.flow("<h3>Titulo</h3>" + "<p>ULTIMA</p>" * 5)
    assert read(layout.finish()).count("ULTIMA") == 5


def test_no_text_leaves_the_page_margins():
    entries = [ProfileEntry(title=f"E{i}", detail="detalle " * 40) for i in range(12)]
    profile = Profile(experience=entries, skills=entries)
    for count in (*range(1, 17), 30):
        pdf = make(profile=profile, requirements=shifted_requirements(count, 12), offer="linea\n\n" * count * 3)
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            for page in document:
                for x0, y0, x1, y1, word, *_ in page.get_text("words"):
                    if y1 < report_pdf.STRIP_HEIGHT:
                        continue
                    assert report_pdf.X0 - 1 <= x0 and x1 <= report_pdf.X1 + 1, (count, page.number, word)
                    assert y1 <= report_pdf.BOTTOM + 4, (count, page.number, word)


def test_every_page_has_the_strip_and_the_network():
    pdf = make(offer="linea de la oferta\n\n" * 120)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        assert document.page_count > 2
        for page in document:
            assert "CANDIDATURAS" in page.get_text()
            lines = [d for d in page.get_drawings() if d["type"] == "s" and d["items"][0][0] == "l"]
            assert len(lines) > 30


def test_entry_taller_than_a_page_is_not_lost():
    profile = Profile(experience=[ProfileEntry(title="Larga", detail="linea\n" * 300 + "CIERRE")])
    text = read(make(profile=profile))
    assert text.count("linea") == 300
    assert "CIERRE" in text


def test_a_block_that_does_not_fit_moves_to_the_next_page():
    layout = report_pdf._Layout()
    layout.y = report_pdf.BOTTOM - 5
    layout.block("<p>ENTERO</p>")
    pages = pages_of(layout.finish())
    assert ["ENTERO" in t for t in pages] == [False, True]
