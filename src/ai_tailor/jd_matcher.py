"""
src/ai_tailor/jd_matcher.py
---------------------------
Deterministic job-description matcher. No LLM.

Finds every inventory skill and topic mentioned in a JD, using exact
word-boundary matching on each skill's name and aliases. Each mention is
weighted by the JD section it appears in:

  requirements / qualifications / must-have   2.0
  responsibilities / what you'll do           1.5
  unlabelled text                             1.0
  preferred / nice-to-have / bonus            1.0
  about us / benefits / EEO / salary          0.0 (ignored)

A term's score is its best section weight plus a small bonus for repeat mentions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.ai_tailor.inventory import Inventory

W_REQUIRED = 2.0
W_RESPONSIBILITIES = 1.5
W_DEFAULT = 1.0
W_PREFERRED = 1.0
W_IGNORED = 0.0

_APOS = "['’]"
_HEADINGS: list[tuple[re.Pattern, float]] = [
    # Order matters: "preferred qualifications" must hit PREFERRED before REQUIRED.
    (re.compile(r"prefer|nice[\s-]to[\s-]have|bonus|\bplus\b|ideal(ly)?\b|desired|good to have|extra credit", re.I), W_PREFERRED),
    (re.compile(
        r"about (us|the (company|team))|who we are|benefit|perk|compensation|salary|pay (range|transparency)|"
        r"equal (employment )?opportunit|\beeo\b|our values|why join|life at|accommodation|privacy notice|"
        r"work environment|physical requirement",
        re.I), W_IGNORED),
    (re.compile(
        r"requirement|qualification|what you" + _APOS + r"?ll (need|bring)|what we" + _APOS + r"?re looking for|"
        r"must[\s-]have|you have|you bring|who you are|minimum|basic|required|skills|about you|your background",
        re.I), W_REQUIRED),
    (re.compile(r"responsibilit|what you" + _APOS + r"?ll do|the role|your role|you will|day[\s-]to[\s-]day|what you will do", re.I),
     W_RESPONSIBILITIES),
]
_INLINE_PREFERRED = re.compile(r"\b(preferred|nice to have|a plus|bonus|ideally)\b", re.I)


@dataclass
class TermHit:
    kind: str            # "skill", "topic" or "gap"
    name: str
    weight: float        # best section weight among mentions
    count: int = 0
    evidence_line: str = ""

    @property
    def score(self) -> float:
        return round(self.weight * (1 + 0.25 * min(self.count - 1, 4)), 3)


@dataclass
class JDMatch:
    skills: dict[str, TermHit] = field(default_factory=dict)
    topics: dict[str, TermHit] = field(default_factory=dict)
    gaps: dict[str, TermHit] = field(default_factory=dict)   # JD tools not in the inventory

    def score(self, kind: str, name: str) -> float:
        hit = (self.skills if kind == "skill" else self.topics).get(name)
        return hit.score if hit else 0.0

    @property
    def empty(self) -> bool:
        return not self.skills and not self.topics


def _is_heading(line: str) -> bool:
    s = line.strip().strip("#*_ ").strip()
    if not s or len(s) > 70 or s.startswith(("-", "•", "*")):
        return False
    head = s.split(":", 1)[0]
    if ":" in s:
        return len(head.split()) <= 6
    # Short line without sentence punctuation, e.g. "Minimum Qualifications"
    return len(s.split()) <= 7 and not re.search(r"[.;,]$", s)


def _heading_weight(text: str) -> float | None:
    for pattern, weight in _HEADINGS:
        if pattern.search(text):
            return weight
    return None


def _compile(spelling: str, case_sensitive: bool) -> re.Pattern:
    """Exact-phrase pattern that won't match inside larger tokens (e.g. 'Go' in 'Google',
    'R' in 'R&D', 'Java' in 'JavaScript', 'Node' in 'Node.js')."""
    body = re.escape(spelling).replace(r"\ ", r"[\s\-]+")
    before = r"(?<![A-Za-z0-9_+#.])"
    after = r"(?![A-Za-z0-9_+#&]|\.[A-Za-z0-9])"
    if len(spelling) <= 2:
        before = r"(?<![A-Za-z0-9_+#./&\-])"
        after = r"(?![A-Za-z0-9_+#&/\-']|\.[A-Za-z0-9])"
    return re.compile(before + body + after, 0 if case_sensitive else re.IGNORECASE)


class JDMatcher:
    def __init__(self, inventory: Inventory):
        self.inv = inventory
        self._patterns: list[tuple[str, str, re.Pattern]] = []
        for sk in inventory.skills.values():
            for sp in sk.spellings:
                self._patterns.append(("skill", sk.name, _compile(sp, sk.case_sensitive)))
        for tp in inventory.topics.values():
            for sp in tp.spellings:
                self._patterns.append(("topic", tp.name, _compile(sp, False)))
        # Unclaimed tools are matched case-sensitively ("Ray", "Spark") for the gap report only.
        for name in inventory.not_claimed:
            self._patterns.append(("gap", name, _compile(name, True)))

    def _terms(self, text: str) -> list[tuple[str, str]]:
        return list(dict.fromkeys((k, n) for k, n, pat in self._patterns if pat.search(text)))

    def match(self, jd_text: str) -> JDMatch:
        result = JDMatch()
        if not jd_text or not jd_text.strip():
            return result

        section_weight = W_DEFAULT
        for raw in jd_text.splitlines():
            line = raw.strip()
            if not line:
                continue
            terms = self._terms(line)

            # Section headings set the weight of the lines below them. A short line that
            # mentions a skill ("Strong skills in SQL") is content, not a heading, unless
            # it is written "Heading: content".
            if _is_heading(line):
                head, _, body = line.partition(":")
                w = _heading_weight(head)
                if w is not None and (not terms or ":" in line):
                    section_weight = w
                    if not body.strip():
                        continue
                    terms = self._terms(body)

            weight = section_weight
            if weight > W_PREFERRED and _INLINE_PREFERRED.search(line):
                weight = W_PREFERRED
            if weight <= 0:
                continue

            for kind, name in terms:
                bucket = {"skill": result.skills, "topic": result.topics, "gap": result.gaps}[kind]
                hit = bucket.get(name)
                if hit is None:
                    hit = bucket[name] = TermHit(kind=kind, name=name, weight=weight, evidence_line=line[:140])
                elif weight > hit.weight:
                    hit.weight = weight
                    hit.evidence_line = line[:140]
                hit.count += 1
        return result
