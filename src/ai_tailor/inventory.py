"""
src/ai_tailor/inventory.py
--------------------------
Loads and validates the two sources of truth for resume content:

  config/skills.yaml    the only skills that may appear on a resume, each with evidence
  config/projects.yaml  the project bank (fixed bullets) plus each project's skill/topic tags

Validation runs on every load and fails loudly, so a typo in either file stops the
pipeline instead of quietly producing a wrong resume.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent.parent
SKILLS_PATH = _ROOT / "config" / "skills.yaml"
PROJECTS_PATH = _ROOT / "config" / "projects.yaml"
EXPERIENCE_PATH = _ROOT / "config" / "experience.yaml"

# Evidence ID meaning "already claimed on the base resume". Role IDs (one per job on the
# base resume, e.g. ACME for ACME_01, ACME_02 bullets) are listed in skills.yaml under
# `experience_roles`.
BASE_EVIDENCE = "BASE"
ROW_IDS = ("SKILLS_LANG", "SKILLS_SWE", "SKILLS_AI_ML")
TRACKS = ("AI_ENGINEERING", "DATA_SCIENCE")


class InventoryError(ValueError):
    """Raised when skills.yaml or projects.yaml is inconsistent."""


@dataclass(frozen=True)
class Skill:
    name: str
    row: str
    aliases: tuple[str, ...]
    case_sensitive: bool
    evidence: tuple[str, ...]

    @property
    def spellings(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


@dataclass(frozen=True)
class Topic:
    name: str
    aliases: tuple[str, ...]

    @property
    def spellings(self) -> tuple[str, ...]:
        return self.aliases


@dataclass(frozen=True)
class RowSpec:
    id: str
    label: str
    max_chars: int
    always: tuple[str, ...]
    default: tuple[str, ...]


@dataclass(frozen=True)
class Project:
    id: str
    header: str
    skills: tuple[str, ...]
    topics: tuple[str, ...]
    bullets: dict[int, tuple[str, ...]]
    bullet_tags: tuple[tuple[str, ...], ...] = ()

    @property
    def display_name(self) -> str:
        m = re.search(r"<span>([^<|]+)", self.header)
        return m.group(1).strip() if m else self.id

    @property
    def is_live(self) -> bool:
        """True when the header links to a live site rather than a GitHub repo."""
        m = re.search(r'href="([^"]+)"', self.header)
        return bool(m) and "github.com" not in m.group(1)

    @property
    def end_ordinal(self) -> int | None:
        """End month of the project's date range as year*12+month; 'Present' sorts newest.
        None if the header's date can't be read."""
        spans = re.findall(r"<span>([^<]*)</span>", self.header)
        if not spans:
            return None
        text = spans[-1].replace("&ndash;", "-").replace("\u2013", "-")
        if re.search(r"present|current|ongoing", text, re.I):
            return 10**6
        found = re.findall(r"([A-Za-z]{3,9})\.?\s+(\d{4})", text)
        if not found:
            return None
        mon, year = found[-1]
        month = _MONTHS.get(mon[:3].lower())
        return int(year) * 12 + month if month else None


@dataclass
class Inventory:
    skills: dict[str, Skill]
    topics: dict[str, Topic]
    rows: dict[str, RowSpec]
    projects: dict[str, Project]
    priority: list[str]
    certifications: dict[str, str]
    data_science_topics: tuple[str, ...]
    experience_tags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    experience_roles: tuple[str, ...] = ()
    not_claimed: tuple[str, ...] = ()
    _lookup: dict[str, str] = field(default_factory=dict, repr=False)

    # ── lookups ────────────────────────────────────────────────────────────
    def resolve_skill(self, text: str) -> Skill | None:
        """Map a skill name or alias (any casing) to its inventory entry."""
        key = _norm(text)
        name = self._lookup.get(key)
        return self.skills[name] if name else None

    def suggest_skills(self, text: str, n: int = 3) -> list[str]:
        pool = {_norm(s): name for name, sk in self.skills.items() for s in sk.spellings}
        hits = difflib.get_close_matches(_norm(text), list(pool), n=n, cutoff=0.6)
        return list(dict.fromkeys(pool[h] for h in hits))

    def resolve_project(self, text: str) -> Project | None:
        """Map a project ID or display name ('Pocket Coach', 'netprobe') to its entry."""
        key = re.sub(r"[^a-z0-9]", "", text.lower())
        for p in self.projects.values():
            if key in (p.id.lower(), re.sub(r"[^a-z0-9]", "", p.display_name.lower())):
                return p
        return None

    def suggest_projects(self, text: str) -> list[str]:
        return difflib.get_close_matches(text.upper(), list(self.projects), n=3, cutoff=0.5)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _as_tuple(value) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


def load_inventory(skills_path: Path | str = SKILLS_PATH,
                   projects_path: Path | str = PROJECTS_PATH,
                   experience_path: Path | str | None = EXPERIENCE_PATH) -> Inventory:
    """Load the YAML files and validate them against each other."""
    with open(skills_path, encoding="utf-8") as f:
        sdata = yaml.safe_load(f) or {}
    with open(projects_path, encoding="utf-8") as f:
        pdata = yaml.safe_load(f) or {}
    edata: dict = {}
    if experience_path and Path(experience_path).exists():
        with open(experience_path, encoding="utf-8") as f:
            edata = yaml.safe_load(f) or {}

    errors: list[str] = []

    skills: dict[str, Skill] = {}
    for name, spec in (sdata.get("skills") or {}).items():
        spec = spec or {}
        skills[str(name)] = Skill(
            name=str(name),
            row=str(spec.get("row", "")),
            aliases=_as_tuple(spec.get("aliases")),
            case_sensitive=bool(spec.get("case_sensitive", False)),
            evidence=_as_tuple(spec.get("evidence")),
        )

    topics = {
        str(name): Topic(name=str(name), aliases=_as_tuple((spec or {}).get("aliases")))
        for name, spec in (sdata.get("topics") or {}).items()
    }

    rows: dict[str, RowSpec] = {}
    for rid, spec in (sdata.get("rows") or {}).items():
        spec = spec or {}
        rows[str(rid)] = RowSpec(
            id=str(rid),
            label=str(spec.get("label", rid)),
            max_chars=int(spec.get("max_chars", 84)),
            always=_as_tuple(spec.get("always")),
            default=_as_tuple(spec.get("default")),
        )

    projects: dict[str, Project] = {}
    for pid, spec in (pdata.get("projects") or {}).items():
        spec = spec or {}
        projects[str(pid)] = Project(
            id=str(pid),
            header=str(spec.get("header", "")),
            skills=_as_tuple(spec.get("skills")),
            topics=_as_tuple(spec.get("topics")),
            bullets={n: _as_tuple(spec.get(f"bullets_{n}")) for n in (2, 3, 4)},
            bullet_tags=tuple(_as_tuple(t) for t in (spec.get("bullet_tags") or [])),
        )

    priority = [p for p in _as_tuple(pdata.get("priority")) if p in projects]
    for p in _as_tuple(pdata.get("priority")):
        if p not in projects:
            errors.append(f"projects.yaml priority lists unknown project '{p}'")
    priority += [p for p in projects if p not in priority]

    certifications = {str(k): str(v) for k, v in (sdata.get("certifications") or {}).items()}
    ds_topics = _as_tuple(sdata.get("data_science_topics"))
    not_claimed = _as_tuple(sdata.get("not_claimed"))
    experience_tags = {str(k): _as_tuple(v) for k, v in (edata.get("bullets") or {}).items()}

    # ── validation ─────────────────────────────────────────────────────────
    if set(rows) != set(ROW_IDS):
        errors.append(f"skills.yaml rows must be exactly {list(ROW_IDS)}, got {list(rows)}")
    for t in TRACKS:
        if t not in certifications:
            errors.append(f"skills.yaml certifications missing track {t}")

    experience_roles = _as_tuple(sdata.get("experience_roles"))
    for role in experience_roles:
        if role in projects:
            errors.append(f"experience role '{role}' clashes with a project ID")
    valid_evidence = {BASE_EVIDENCE, *experience_roles, *projects}
    lookup: dict[str, str] = {}
    for sk in skills.values():
        if sk.row not in ROW_IDS:
            errors.append(f"skill '{sk.name}' has unknown row '{sk.row}'")
        if not sk.evidence:
            errors.append(f"skill '{sk.name}' has no evidence")
        for ev in sk.evidence:
            if ev not in valid_evidence:
                errors.append(f"skill '{sk.name}' cites unknown evidence '{ev}'")
        for spelling in sk.spellings:
            key = _norm(spelling)
            if key in lookup and lookup[key] != sk.name:
                errors.append(f"alias '{spelling}' is used by both '{lookup[key]}' and '{sk.name}'")
            lookup[key] = sk.name

    for name in not_claimed:
        if _norm(name) in lookup:
            errors.append(f"not_claimed lists '{name}', which is a claimed skill or alias of '{lookup[_norm(name)]}'")
    for name in topics:
        if name in skills:
            errors.append(f"'{name}' is both a skill and a topic")

    def check_tags(owner: str, evidence_id: str, tags: tuple[str, ...]) -> None:
        for tag in tags:
            if tag in skills:
                if evidence_id not in skills[tag].evidence:
                    errors.append(f"{owner} is tagged with '{tag}' but that skill does not cite {evidence_id}")
            elif tag not in topics:
                errors.append(f"{owner} is tagged with unknown skill/topic '{tag}'")

    for bid, tags in experience_tags.items():
        role = bid.rsplit("_", 1)[0]
        if role not in experience_roles:
            errors.append(f"experience.yaml: '{bid}' should be <ROLE>_<n> with ROLE listed in skills.yaml "
                          f"experience_roles ({', '.join(experience_roles) or 'none listed'})")
        check_tags(f"experience bullet {bid}", role, tags)

    for t in ds_topics:
        if t not in topics:
            errors.append(f"data_science_topics lists unknown topic '{t}'")

    for row in rows.values():
        for name in (*row.always, *row.default):
            sk = skills.get(name)
            if sk is None:
                errors.append(f"row {row.id} lists '{name}', which is not in the skills inventory")
            elif sk.row != row.id:
                errors.append(f"row {row.id} lists '{name}', but that skill belongs to {sk.row}")
        for name in row.always:
            if name not in row.default:
                errors.append(f"row {row.id}: always-skill '{name}' must also be in default")

    for p in projects.values():
        if not p.header:
            errors.append(f"project {p.id} has no header")
        elif p.end_ordinal is None:
            errors.append(f"project {p.id}: can't read a date like 'Nov 2026' or 'Present' in its header")
        for name in p.skills:
            if name not in skills:
                errors.append(f"project {p.id} is tagged with unknown skill '{name}'")
            elif p.id not in skills[name].evidence:
                errors.append(f"project {p.id} is tagged with '{name}' but that skill does not cite {p.id} as evidence")
        for t in p.topics:
            if t not in topics:
                errors.append(f"project {p.id} is tagged with unknown topic '{t}'")
        for n in (2, 3, 4):
            if len(p.bullets[n]) != n:
                errors.append(f"project {p.id} bullets_{n} has {len(p.bullets[n])} bullets, expected {n}")
        if p.bullet_tags:
            if len(p.bullet_tags) != len(p.bullets[4]):
                errors.append(f"project {p.id}: bullet_tags needs one entry per bullets_4 bullet")
            for i, tags in enumerate(p.bullet_tags, 1):
                check_tags(f"project {p.id} bullet {i}", p.id, tags)
        if not set(p.bullets[2]) <= set(p.bullets[3]) <= set(p.bullets[4]):
            errors.append(f"project {p.id}: bullets_2 must be a subset of bullets_3, and bullets_3 of bullets_4")

    if errors:
        raise InventoryError("Resume inventory is inconsistent:\n  - " + "\n  - ".join(errors))

    return Inventory(
        skills=skills,
        topics=topics,
        rows=rows,
        projects=projects,
        priority=priority,
        certifications=certifications,
        data_science_topics=ds_topics,
        experience_tags=experience_tags,
        experience_roles=experience_roles,
        not_claimed=not_claimed,
        _lookup=lookup,
    )


@lru_cache(maxsize=1)
def default_inventory() -> Inventory:
    return load_inventory()
