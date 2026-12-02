"""
src/renderer/ats_check.py
-------------------------
Reads the rendered PDF back the way an ATS would (plain text extraction plus link
annotations) and reports anything that didn't survive: a skill whose text came out
garbled, a project name that's missing, or a link that isn't clickable.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from pypdf import PdfReader


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)          # folds ligatures like "ﬁ" -> "fi"
    text = text.replace("–", "-").replace("—", "-").replace(" ", " ")
    text = re.sub(r"-\s*\n\s*", "-", text)              # rejoin words split at a hyphen
    return re.sub(r"\s+", " ", text).lower()


def extract(pdf_path: Path | str) -> tuple[str, set[str]]:
    reader = PdfReader(str(pdf_path))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    links: set[str] = set()
    for page in reader.pages:
        for annot in page.get("/Annots") or []:
            obj = annot.get_object()
            uri = (obj.get("/A") or {}).get("/URI")
            if uri:
                links.add(str(uri))
    return text, links


def check_pdf(pdf_path: Path | str, expected_text: list[str], expected_links: list[str]) -> list[str]:
    """Return a list of problems; empty means the PDF reads back cleanly."""
    text, links = extract(pdf_path)
    norm = _normalize(text)
    squashed = norm.replace(" ", "")
    problems: list[str] = []
    for term in dict.fromkeys(t for t in expected_text if t and t.strip()):
        t = _normalize(term)
        # Justified text can drop or add spaces; accept a match with spaces removed.
        if t not in norm and t.replace(" ", "") not in squashed:
            problems.append(f"text not readable: '{term}'")
    norm_links = {l.rstrip("/") for l in links}
    for href in dict.fromkeys(expected_links):
        if href.rstrip("/") not in norm_links:
            problems.append(f"link not clickable: {href}")
    return problems
