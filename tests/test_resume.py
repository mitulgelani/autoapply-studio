from __future__ import annotations

import sys
from pathlib import Path

import pytest

from packages.core.resume import (ImportedField, ResumeError, UnconfirmedSuggestion, extract_text,
                                  parse_resume, split_sections, values_to_store)
from packages.synth.resume_fill import suggest_missing
from tests.fakes import FakeGroq

RESUME = """\
ASHA EXAMPLE
Senior Python Developer
Pune, India | +91 98765 43210 | asha.example@mail.com
linkedin.com/in/asha-example | github.com/ashaex | https://asha.example.com

SUMMARY
Backend developer who likes small, tested services.

WORK EXPERIENCE
Senior Python Developer, Acme Corp          Jan 2021 - Present
• Cut report time from 40 minutes to 3.
Globex Ltd | Software Engineer | Mar 2018 - Dec 2020
- Built a payments API.

EDUCATION
B.E. Computer Science, Pune University, 2017

SKILLS
Languages: Python, SQL
Frameworks: Django, FastAPI; AWS (S3, Lambda)
"""


def values(text: str) -> dict[str, object]:
    return {k: f.value for k, f in parse_resume(text, today=(2026, 1)).fields.items()}


def test_parses_a_whole_resume() -> None:
    assert values(RESUME) == {
        "full_name": "Asha Example", "first_name": "Asha", "last_name": "Example",
        "email": "asha.example@mail.com", "phone": "+91 98765 43210",
        "current_location": "Pune, India",
        "linkedin_url": "https://linkedin.com/in/asha-example",
        "github_url": "https://github.com/ashaex",
        "portfolio_url": "https://asha.example.com",
        "years_experience": 7,  # 34 + 60 months
        "skills": ["Python", "SQL", "Django", "FastAPI", "AWS (S3, Lambda)"],
        "past_titles": ["Senior Python Developer", "Software Engineer"],
        "work_history": ["Senior Python Developer | Acme Corp | Jan 2021 - Present",
                         "Software Engineer | Globex Ltd | Mar 2018 - Dec 2020"],
        "education": ["B.E. Computer Science, Pune University, 2017"],
    }


@pytest.mark.parametrize("block, expected", [
    ("Software Engineer\nInitech | 2019 - 2021", "Software Engineer | Initech | 2019 - 2021"),
    ("Data Analyst at Initech\n05/2019 - 06/2021", "Data Analyst | Initech | 05/2019 - 06/2021"),
    ("Initech (2019 - 2021)\nData Analyst", "Data Analyst | Initech | 2019 - 2021"),
    ("Initech, 2019 - 2021", "(title?) | Initech | 2019 - 2021"),  # says so, does not invent
])
def test_job_layouts(block: str, expected: str) -> None:
    assert values(f"Experience\n{block}")["work_history"] == [expected]


def test_overlapping_jobs_count_once() -> None:
    text = "Experience\nEngineer | A | 2018 - 2021\nConsultant | B | 2019 - 2021"
    assert values(text)["years_experience"] == 3


@pytest.mark.parametrize("line, expected", [
    ("6+ years of professional experience.", 6),
    ("6 years of experience with Django", None),  # narrower than the total
    ("6 years of React experience", None),
])
def test_only_a_total_counts_as_years_of_experience(line: str, expected: int | None) -> None:
    assert values(f"Summary\n{line}").get("years_experience") == expected


def test_doubtful_values_are_left_empty() -> None:
    result = parse_resume("Resume\nWorked 2019 - 2021 on things")
    assert result.fields == {}
    assert "phone" in result.missing and "full_name" in result.missing


def test_long_name_is_not_split() -> None:
    found = values("Maria del Carmen Lopez\nmaria@example.com")
    assert found["full_name"] == "Maria del Carmen Lopez" and "first_name" not in found


def test_inline_section() -> None:
    assert split_sections("Skills: Python, Go")["skills"] == [" Python, Go"]


# -- model suggestions -------------------------------------------------------------------
def test_model_fills_only_gaps_and_only_with_text_from_the_resume() -> None:
    result = parse_resume("Asha Example\nasha@example.com\nHome base is Pune these days")
    llm = FakeGroq({"email": "other@example.com", "current_location": "Pune",
                    "phone": "+1 555 010 9999", "skills": ["Python"], "years_experience": 9})
    assert [i.key for i in suggest_missing(result, llm)] == ["current_location"]
    assert result.fields["email"].value == "asha@example.com"
    assert "- email" not in llm.calls[0][2]  # never asked about what is already known


def test_suggestions_must_be_confirmed(tmp_path: Path) -> None:
    item = ImportedField("current_location", "Pune", "suggested")
    with pytest.raises(UnconfirmedSuggestion, match="only a suggestion"):
        values_to_store([ImportedField("email", "a@b.co", "found"), item])
    item.confirmed = True
    assert values_to_store([item]) == {"current_location": "Pune"}


# -- files -------------------------------------------------------------------------------
def test_txt_encodings(tmp_path: Path) -> None:
    path = tmp_path / "cv.txt"
    for encoding in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
        path.write_bytes("José Example".encode(encoding))
        assert extract_text(path) == "José Example"


def test_unreadable_files_say_what_to_do(tmp_path: Path) -> None:
    empty = tmp_path / "cv.txt"
    empty.write_text("  \n", encoding="utf-8")
    with pytest.raises(ResumeError, match="scanned"):
        extract_text(empty)
    with pytest.raises(ResumeError, match="not supported"):
        extract_text(tmp_path / "cv.odt")
    with pytest.raises(ResumeError, match="not found"):
        extract_text(tmp_path / "gone.pdf")


@pytest.mark.parametrize("suffix, module, package", [
    (".pdf", "pypdf", "pypdf"), (".docx", "docx", "python-docx")])
def test_missing_reader_is_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     suffix: str, module: str, package: str) -> None:
    path = tmp_path / f"cv{suffix}"
    path.write_bytes(b"anything")
    monkeypatch.setitem(sys.modules, module, None)  # makes the import fail
    with pytest.raises(ResumeError, match=f"install {package} to read"):
        extract_text(path)


def make_pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with real text."""
    shown = " ".join(f"({line}) Tj 0 -16 Td" for line in lines)
    stream = f"BT /F1 11 Tf 50 750 Td {shown} ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n"
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start


def test_pdf(tmp_path: Path) -> None:
    pytest.importorskip("pypdf")
    path = tmp_path / "cv.pdf"
    path.write_bytes(make_pdf(["Asha Example", "asha@example.com", "Skills", "Python, Django"]))
    found = values(extract_text(path))
    assert (found["full_name"], found["email"]) == ("Asha Example", "asha@example.com")
    assert found["skills"] == ["Python", "Django"]


def test_docx_with_a_table(tmp_path: Path) -> None:
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Asha Example")
    cells = document.add_table(rows=1, cols=2).rows[0].cells
    cells[0].text, cells[1].text = "asha@example.com", "Pune, India"
    path = tmp_path / "cv.docx"
    document.save(str(path))
    found = values(extract_text(path))
    assert (found["full_name"], found["email"], found["current_location"]) == (
        "Asha Example", "asha@example.com", "Pune, India")
