"""Resume import: read a PDF, DOCX or TXT file and pull profile fields out with plain rules.

No model is involved here. Every value records where it came from:

  found       copied from the resume by a rule
  calculated  worked out from something found (years from date ranges, a split name)
  suggested   proposed by the model (see synth/resume_fill.py); stored only once confirmed

Rules prefer returning nothing over returning something doubtful: a blank box gets filled in by
the user, a wrong value might be sent to an employer.
"""
from __future__ import annotations

import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .matching import skills_from_resume
from .profile_schema import BY_KEY, coerce

FOUND, CALCULATED, SUGGESTED = "found", "calculated", "suggested"
SUPPORTED = (".pdf", ".docx", ".txt", ".md")

# What an import tries to fill, in the order the import screen shows it.
IMPORT_KEYS = ("full_name", "first_name", "last_name", "email", "phone", "current_location",
               "linkedin_url", "github_url", "portfolio_url", "years_experience", "skills",
               "past_titles", "work_history", "education")


class ResumeError(ValueError):
    """The file cannot be read. The message says what the user can do about it."""


class UnconfirmedSuggestion(ValueError):
    pass


@dataclass
class ImportedField:
    key: str
    value: Any
    origin: str
    confirmed: bool = False

    @property
    def needs_confirmation(self) -> bool:
        return self.origin == SUGGESTED and not self.confirmed


@dataclass
class ResumeImport:
    text: str
    fields: dict[str, ImportedField] = field(default_factory=dict)

    @property
    def missing(self) -> list[str]:
        return [k for k in IMPORT_KEYS if k not in self.fields]

    def add(self, key: str, value: Any, origin: str) -> None:
        if value not in ("", None, []) and key not in self.fields:
            self.fields[key] = ImportedField(key, value, origin)


# -- reading files --------------------------------------------------------------------
def extract_text(path: str | Path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED:
        raise ResumeError(f"{suffix or 'this file type'} is not supported. "
                          "Use a PDF, DOCX or TXT file.")
    if not path.is_file():
        raise ResumeError(f"file not found: {path}")
    if suffix == ".pdf":
        text = _read_pdf(path)
    elif suffix == ".docx":
        text = _read_docx(path)
    else:
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
    if not text.strip():
        raise ResumeError("no text found in this file. A scanned resume is a picture; "
                          "export it from your word processor instead.")
    return text


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ResumeError("install pypdf to read PDF files (pip install pypdf), "
                          "or save the resume as TXT") from exc
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ResumeError("this PDF is password-protected. Save an unprotected copy first.")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ResumeError:
        raise
    except Exception as exc:  # pypdf raises many types on damaged files
        raise ResumeError(f"this PDF could not be read: {exc}") from exc


def _read_docx(path: Path) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise ResumeError("install python-docx to read DOCX files (pip install python-docx), "
                          "or save the resume as TXT") from exc
    try:
        lines: list[str] = []
        for block in Document(str(path)).iter_inner_content():
            if hasattr(block, "rows"):  # a table: many resumes use one for the layout
                for row in block.rows:
                    cells: list[str] = []
                    for cell in row.cells:  # merged cells are reported more than once
                        if cell.text.strip() and cell.text not in cells:
                            cells.append(cell.text)
                    lines += "\n".join(cells).splitlines()
            else:
                lines.append(block.text)
        return "\n".join(lines)
    except Exception as exc:
        raise ResumeError(f"this DOCX could not be read: {exc}") from exc


# -- sections -------------------------------------------------------------------------
_HEADINGS = {
    "experience": r"((work|professional|relevant|employment|career) )?(experience|history)"
                  r"|employment",
    "education": r"education( and training)?|academic (background|qualifications)|qualifications",
    "skills": r"((technical|key|core|professional) )?(skills|competencies)"
              r"|skills and (tools|technologies)|technologies|tech stack",
    "other": r"(professional |career )?(summary|profile|objective)|about( me)?|(personal )?projects"
             r"|certifications?|awards|publications|languages|interests|hobbies|references"
             r"|volunteering|achievements|courses",
}
_BULLET = re.compile(r"^\s*(?:[•●▪◦‣·*○■]|[-–—](?=\s))\s*")
_SPLIT = re.compile(r"\s*[|•·;]\s*|\t+|\s{3,}")


def _heading(line: str) -> str | None:
    words = re.sub(r"[^a-z ]", "", line.lower().replace("&", "and"))
    words = re.sub(r"\s+", " ", words).strip()
    if not words or len(line.strip()) > 45:
        return None
    return next((name for name, rx in _HEADINGS.items() if re.fullmatch(rx, words)), None)


def split_sections(text: str) -> dict[str, list[str]]:
    """Lines per section. Everything above the first heading is 'header'."""
    sections: dict[str, list[str]] = {"header": []}
    current = "header"
    for line in text.replace("\u00a0", " ").splitlines():
        name = _heading(line)
        rest = ""
        if name is None and ":" in line:  # "Skills: Python, Django" on one line
            before, _, after = line.partition(":")
            inline = _heading(before)
            if after.strip() and inline in ("skills", "education"):
                name, rest = inline, after
        if name:
            current = name
            sections.setdefault(current, [])
            line = rest
        if line.strip():
            sections[current].append(line.rstrip())
    return sections


# -- contact details ------------------------------------------------------------------
_TITLE_WORD = re.compile(
    r"\b(engineer|developer|manager|analyst|designer|consultant|architect|administrator|scientist"
    r"|lead|director|officer|specialist|intern|associate|assistant|programmer|tester|technician"
    r"|coordinator|executive|representative|accountant|nurse|teacher|writer|editor|recruiter"
    r"|founder|president|head|supervisor|trainer|cto|ceo|cfo|vp|sre)\b", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w/.])\+?\(?\d[\d \t().-]{6,18}\d(?!\w)")
_YEAR_RANGE = re.compile(r"^(19|20)\d{2}\s*[-–.]\s*(19|20)?\d{2}\b")
_PHONE_LABEL = re.compile(r"\b(phone|mobile|tel|cell|contact)\b", re.I)
_URL = re.compile(r"(?:https?://|www\.)[^\s|,;<>()]+", re.I)
_LINKEDIN = re.compile(r"(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%.-]+", re.I)
_GITHUB = re.compile(r"(?<![\w.])github\.com/[\w-]+", re.I)
_LOCATION_LABEL = re.compile(
    r"^(?:current )?(?:location|address|city)\s*:\s*(.+)$|^based in\s+(.+)$", re.I)
_WORDS = r"[^\W\d_]+(?:[ .'-]+[^\W\d_]+)*"  # letters of any alphabet
_PLACE = re.compile(rf"{_WORDS},\s*{_WORDS}(?:,\s*{_WORDS})?")
_PARTICLES = {"de", "del", "la", "da", "dos", "van", "der", "den", "von", "bin", "binti", "al", "el"}
_NAME_WORD = re.compile(r"[^\W\d_]+\.?(?:['’-][^\W\d_]+)*")


def _name(header: list[str]) -> str:
    for line in header[:5]:
        text = re.sub(r"^name\s*:\s*", "", _SPLIT.split(line.strip())[0], flags=re.I).strip()
        words = text.split()
        if not 2 <= len(words) <= 4 or _TITLE_WORD.search(text) \
                or re.search(r"resume|curriculum|vitae", text, re.I) \
                or not all(_NAME_WORD.fullmatch(w) and (not w[0].islower() or w in _PARTICLES)
                           for w in words):
            continue
        return text.title() if text.isupper() else text
    return ""


def _phone(header: list[str], everything: list[str]) -> str:
    for line in header + [line for line in everything if _PHONE_LABEL.search(line)]:
        for match in _PHONE.finditer(line):
            digits = re.sub(r"\D", "", match.group())
            if 8 <= len(digits) <= 15 and not _YEAR_RANGE.match(match.group()):
                return re.sub(r"\s+", " ", match.group()).strip()
    return ""


def _location(header: list[str], name: str) -> str:
    segments = [s.strip() for line in header for s in _SPLIT.split(line) if s.strip()]
    for segment in segments:
        match = _LOCATION_LABEL.match(segment)
        if match:
            return (match.group(1) or match.group(2)).strip()
    for segment in segments:
        if len(segment) <= 50 and segment != name and not segment[0].islower() \
                and not _TITLE_WORD.search(segment) and _PLACE.fullmatch(segment):
            return segment
    return ""


# -- skills ---------------------------------------------------------------------------
def _skills(lines: list[str]) -> list[str]:
    found: dict[str, str] = {}
    for line in lines:
        line = _BULLET.sub("", line)
        line = re.sub(r"^[A-Za-z][A-Za-z &/]{1,30}:\s*", "", line)  # "Languages: Python, ..."
        for part in re.split(r"[,;|•·](?![^(]*\))|\t+|\s{3,}", line):
            part = part.strip(" ")
            if part and len(part) <= 40 and len(part.split()) <= 4:
                found.setdefault(part.lower(), part)
    return list(found.values())


# -- work history ---------------------------------------------------------------------
_MONTHS = ("jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
           "|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_DATE = rf"(?:(?:{_MONTHS})\.?,?\s+|[01]?\d/)?(?:19|20)\d\d"
_RANGE = re.compile(rf"\b(?P<start>{_DATE})\s*(?:-|–|—|\bto\b|\buntil\b)\s*"
                    rf"(?P<end>{_DATE}|present|current|now|today|ongoing)\b", re.I)
_PARTS = re.compile(r"\s+at\s+|\s*[|•·]\s*|\s+[-–—]\s+|\t+|\s{3,}"
                    r"|,\s+(?!(?:inc|llc|ltd|corp|co|gmbh|pvt|private|limited)\b)", re.I)


@dataclass(frozen=True)
class Job:
    title: str
    company: str
    start: str
    end: str

    def line(self) -> str:
        return " | ".join([self.title or "(title?)", self.company or "(company?)",
                           f"{self.start} - {self.end}"])


def _parts(text: str) -> list[str]:
    return [p for p in (x.strip(" ,|-–—") for x in _PARTS.split(text)) if p]


def _jobs(lines: list[str]) -> list[Job]:
    jobs: list[Job] = []
    used: set[int] = set()

    def neighbour(index: int) -> list[str]:
        """Parts of a line that looks like a job heading rather than description text."""
        if not 0 <= index < len(lines) or index in used:
            return []
        line = lines[index]
        if _BULLET.match(line) or _RANGE.search(line) or len(line) > 90 \
                or line.rstrip().endswith("."):
            return []
        used.add(index)
        return _parts(line)

    def has_title(parts: list[str]) -> bool:
        return any(_TITLE_WORD.search(p) for p in parts)

    for i, line in enumerate(lines):
        match = _RANGE.search(line)
        if match is None or _BULLET.match(line):
            continue
        used.add(i)
        before = re.sub(r"[(\[]\s*$", "", line[:match.start()])
        after = re.sub(r"^\s*[)\]]", "", line[match.end():])
        parts = _parts(before) + _parts(after)
        if len(parts) < 2 or not has_title(parts):
            parts = neighbour(i - 1) + parts
            if len(parts) < 2:
                parts = neighbour(i - 2) + parts
        if len(parts) < 2 or not has_title(parts):
            parts += neighbour(i + 1)
        title = next((p for p in parts if _TITLE_WORD.search(p)), "")
        company = next((p for p in parts if not _TITLE_WORD.search(p)), "")
        if title or company:
            jobs.append(Job(title, company, match["start"].strip(), match["end"].strip()))
    return jobs


def _month(date: str, now: int, *, end: bool) -> int:
    """Months since year 0. An end month counts in full; a bare year means its January."""
    match = re.search(r"((?:19|20)\d\d)$", date)
    if match is None:
        return now  # "present" and its synonyms
    before = date[:match.start()].strip(" .,/").lower()
    index = int(match.group(1)) * 12
    if not before:
        return index
    names = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    number = int(before) - 1 if before.isdigit() else names.index(before[:3])
    return index + min(max(number, 0), 11) + (1 if end else 0)


def years_from_jobs(jobs: Iterable[Job], today: tuple[int, int] | None = None) -> int:
    """Whole years covered by the jobs, rounded down. Overlapping jobs count once."""
    year, month = today or time.localtime()[:2]
    now = year * 12 + month - 1
    spans = sorted((_month(j.start, now, end=False), min(_month(j.end, now, end=True), now))
                   for j in jobs)
    total, reached = 0, 0
    for start, end in spans:
        start = max(start, reached)
        if end > start:
            total += end - start
            reached = end
    return total // 12


# "5 years of experience" states the total. "... experience with Django" does not.
_STATED_YEARS = re.compile(
    r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?"
    r"(?:(?:total|professional|overall|work|working|industry|combined)\s+)*experience\b"
    r"(?!\s+(?:with|in|using)\b)|total (?:work )?experience\s*:\s*(\d{1,2}(?:\.\d)?)", re.I)


# -- the parser -------------------------------------------------------------------------
def parse_resume(text: str, today: tuple[int, int] | None = None) -> ResumeImport:
    result = ResumeImport(text)
    sections = split_sections(text)
    header = sections["header"]
    lines = [line for block in sections.values() for line in block]
    joined = "\n".join(lines)

    name = _name(header)
    result.add("full_name", name, FOUND)
    if len(name.split()) == 2:  # with three or more words, where to split is a guess
        result.add("first_name", name.split()[0], CALCULATED)
        result.add("last_name", name.split()[1], CALCULATED)
    email = _EMAIL.search(joined)
    result.add("email", email.group().rstrip(".") if email else "", FOUND)
    result.add("phone", _phone(header, lines), FOUND)
    result.add("current_location", _location(header, name), FOUND)
    for key, pattern in (("linkedin_url", _LINKEDIN), ("github_url", _GITHUB)):
        match = pattern.search(joined)
        result.add(key, f"https://{match.group().rstrip('.')}" if match else "", FOUND)
    for match in _URL.finditer("\n".join(header)):
        url = match.group().rstrip("./")
        if not re.search(r"linkedin\.com|github\.com", url, re.I):
            result.add("portfolio_url", url if "://" in url else f"https://{url}", FOUND)
            break

    result.add("skills", _skills(sections.get("skills", [])) or skills_from_resume(text), FOUND)
    jobs = _jobs(sections.get("experience", []))
    stated = _STATED_YEARS.search(joined)
    if stated:
        result.add("years_experience", coerce("years_experience", stated[1] or stated[2]), FOUND)
    else:
        result.add("years_experience", years_from_jobs(jobs, today) or None, CALCULATED)
    result.add("past_titles", list(dict.fromkeys(j.title for j in jobs if j.title)), FOUND)
    result.add("work_history", [j.line() for j in jobs], FOUND)
    result.add("education",
               [_BULLET.sub("", line).strip() for line in sections.get("education", [])][:12],
               FOUND)
    return result


def values_to_store(fields: Iterable[ImportedField]) -> dict[str, object]:
    """Validated values, or an error naming the first suggestion nobody confirmed."""
    result: dict[str, object] = {}
    for item in fields:
        if item.needs_confirmation:
            raise UnconfirmedSuggestion(
                f"'{BY_KEY[item.key].label}' is only a suggestion. Confirm it or clear it first.")
        result[item.key] = coerce(item.key, item.value)
    return result
