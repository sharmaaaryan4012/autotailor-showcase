"""
src/filtering/fit.py
--------------------
Rule-based fit score for a job (0-100). No LLM.

Uses the same inventory and JD matcher as the resume engine, so the score
reflects what can honestly be put on the resume.

  coverage  35%  share of the JD's named tools you have (gaps from not_claimed count against)
  depth     20%  how much matched skill weight there is in absolute terms
  projects  20%  how strongly your best project matches the JD
  title     25%  role family, plus a big boost for entry-level / new-grad titles
  +5 if the JD itself says new grad / recent graduate / early career
  -10 if it asks for 2+ years (3+ is already a hard reject)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.ai_tailor.inventory import Inventory, default_inventory
from src.ai_tailor.jd_matcher import JDMatch, JDMatcher
from src.ai_tailor.selector import choose_track, score_projects

WEIGHTS = {"coverage": 0.35, "depth": 0.20, "projects": 0.20, "title": 0.25}
DEPTH_SATURATION = 12.0      # matched skill score at which depth maxes out
PROJECT_SATURATION = 25.0    # best project score at which the project part maxes out

_CORE_ROLE_RE = re.compile(
    r"\b(?:machine\s+learning|ml|ai|applied\s+(?:ai|ml)|llm|deep\s+learning|nlp|computer\s+vision|"
    r"data\s+scien\w*|inference|mlops)\b", re.I)
_SWE_ROLE_RE = re.compile(
    r"\b(?:software\s+(?:engineer|developer)|swe|sde|backend|back[\s-]end|full[\s-]?stack|"
    r"platform|infrastructure|data\s+engineer\w*|forward\s+deployed|member\s+of\s+technical\s+staff)\b", re.I)
_ENTRY_RE = re.compile(
    r"\b(?:new\s+grad\w*|university\s+grad\w*|college\s+grad\w*|graduate|early\s+career|entry[\s-]level|"
    r"junior|jr\.?|associate|engineer\s+(?:i|1)|(?:i|1)\b(?=\s*[,(\-]|$))", re.I)
_JD_ENTRY_RE = re.compile(
    r"\b(?:new\s+grad\w*|recent\s+grad\w*|university\s+grad\w*|early[\s-]career|entry[\s-]level|"
    r"class\s+of\s+20\d\d|graduating\s+in|0\s*[-\u2013]\s*[12]\s+years?)\b", re.I)
_TWO_YEARS_RE = re.compile(r"\b(?:2|two)\s*\+?\s*(?:or\s+more\s+)?years?\b", re.I)


@dataclass
class FitResult:
    score: int
    track: str
    parts: dict[str, float]
    penalties: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    top_projects: list[str] = field(default_factory=list)
    match: JDMatch | None = None

    def summary(self) -> str:
        parts = ", ".join(f"{k} {v * 100:.0f}%" for k, v in self.parts.items())
        pen = f" | adjustments: {'; '.join(self.penalties)}" if self.penalties else ""
        return f"fit {self.score}/100 ({parts}){pen}"


def title_score(title: str) -> float:
    t = title or ""
    if _CORE_ROLE_RE.search(t):
        base = 0.6
    elif _SWE_ROLE_RE.search(t):
        base = 0.4
    else:
        base = 0.1
    if _ENTRY_RE.search(t):
        base += 0.4
    return min(base, 1.0)


def score_job(title: str, jd_text: str, inv: Inventory | None = None) -> FitResult:
    inv = inv or default_inventory()
    match = JDMatcher(inv).match(jd_text or "")

    have = sum(h.score for h in match.skills.values())
    missing = sum(h.score for h in match.gaps.values())
    coverage = have / (have + missing) if (have + missing) > 0 else 0.5
    depth = min(1.0, have / DEPTH_SATURATION)

    proj = score_projects(inv, match)
    ranked = sorted(proj.items(), key=lambda kv: -kv[1][0])
    best = ranked[0][1][0] if ranked else 0.0
    projects = min(1.0, best / PROJECT_SATURATION)

    parts = {"coverage": coverage, "depth": depth, "projects": projects, "title": title_score(title)}
    raw = 100 * sum(WEIGHTS[k] * v for k, v in parts.items())

    penalties: list[str] = []
    body = jd_text or ""
    if title and body.startswith(title):
        body = body.split("\n", 1)[1] if "\n" in body else ""   # don't count the title twice
    e = _JD_ENTRY_RE.search(body)
    if e:
        penalties.append(f"JD says '{e.group(0)}' (+5)")
        raw += 5
    m = _TWO_YEARS_RE.search(jd_text or "")
    if m:
        penalties.append(f"asks for '{m.group(0)}' (-10)")
        raw -= 10

    track, _ = choose_track(inv, match, None, title)
    return FitResult(
        score=max(0, min(100, round(raw))),
        track=track,
        parts={k: round(v, 3) for k, v in parts.items()},
        penalties=penalties,
        matched_skills=[h.name for h in sorted(match.skills.values(), key=lambda h: -h.score)],
        gaps=[h.name for h in sorted(match.gaps.values(), key=lambda h: -h.score)],
        top_projects=[pid for pid, (sc, _) in ranked[:3] if sc > 0],
        match=match,
    )
