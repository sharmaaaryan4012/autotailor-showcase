"""
src/ai_tailor/selector.py
-------------------------
Deterministic selection of projects, skills and track for one resume.

Priority, highest first:
  1. Pins (projects / skills the user names on a manual run)
  2. JD matches from jd_matcher (scored, never invented: only inventory entries)
  3. Defaults from config/skills.yaml and the project priority list

Project score = sum over the project's tagged skills/topics that the JD mentions of
    term_score * idf,   idf = ln(1 + N / projects_tagged_with_term)
so a skill every project has (Python) counts for little, and a rare one (Qiskit) counts a lot.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from src.ai_tailor.inventory import Inventory, TRACKS
from src.ai_tailor.jd_matcher import JDMatch, JDMatcher

# Bullet layouts for the projects section. The page has room for 12 project lines
# (headers + bullets, every bullet one line): 3 projects = 3 + 4+3+2 = 12 lines.
# 2 projects can show at most 4+4 = 10 lines, so auto mode always picks 3.
LAYOUTS: dict[int, tuple[int, ...]] = {2: (4, 4), 3: (4, 3, 2)}


class SelectionError(ValueError):
    """Raised for pins that can't be honoured (unknown name, too long for its line, etc.)."""


@dataclass
class ProjectChoice:
    id: str
    bullets: int
    score: float
    reason: str
    matched: list[str] = field(default_factory=list)
    bullet_indices: list[int] = field(default_factory=list)   # 0-based into bullets_4, display order
    bullet_reason: str = "default"


@dataclass
class SkillChoice:
    name: str
    reason: str          # pinned / always / jd / default


@dataclass
class ResumePlan:
    track: str
    track_reason: str
    projects: list[ProjectChoice]
    skills: dict[str, list[SkillChoice]]
    match: JDMatch
    project_scores: dict[str, float]
    dropped_skills: list[tuple[str, str]] = field(default_factory=list)   # (skill, why)
    notes: list[str] = field(default_factory=list)
    excluded_projects: list[str] = field(default_factory=list)
    excluded_skills: list[str] = field(default_factory=list)
    experience_moves: list[str] = field(default_factory=list)   # filled in by builder


# ── pins ───────────────────────────────────────────────────────────────────

def resolve_project_pins(inv: Inventory, names: list[str] | None, strict: bool = True,
                         notes: list[str] | None = None, limit: int | None = 3) -> list[str]:
    out: list[str] = []
    for raw in names or []:
        if not raw or not raw.strip():
            continue
        p = inv.resolve_project(raw)
        if p is None:
            msg = f"Unknown project '{raw}'."
            hint = inv.suggest_projects(raw)
            if hint:
                msg += f" Did you mean: {', '.join(hint)}?"
            msg += f" Valid IDs: {', '.join(inv.projects)}"
            if strict:
                raise SelectionError(msg)
            if notes is not None:
                notes.append(f"Ignored project suggestion '{raw}' (not in projects.yaml)")
            continue
        if p.id not in out:
            out.append(p.id)
    if limit is not None and len(out) > limit:
        if strict:
            raise SelectionError(f"At most 3 projects fit on one page; got {len(out)}: {', '.join(out)}")
        out = out[:3]
    return out


def resolve_skill_pins(inv: Inventory, names: list[str] | None, strict: bool = True,
                       notes: list[str] | None = None) -> list[str]:
    out: list[str] = []
    for raw in names or []:
        if not raw or not raw.strip():
            continue
        sk = inv.resolve_skill(raw)
        if sk is None:
            if strict:
                msg = (f"'{raw}' is not in config/skills.yaml, so it can't go on the resume. "
                       f"Add it there with evidence if you really have it.")
                hint = inv.suggest_skills(raw)
                if hint:
                    msg += f" Close matches: {', '.join(hint)}"
                raise SelectionError(msg)
            if notes is not None:
                notes.append(f"Dropped keyword '{raw}' (not in the skills inventory)")
            continue
        if sk.name not in out:
            out.append(sk.name)
    return out


# ── scoring ────────────────────────────────────────────────────────────────

def score_projects(inv: Inventory, match: JDMatch) -> dict[str, tuple[float, list[str]]]:
    n = len(inv.projects)
    df_skill: dict[str, int] = {}
    df_topic: dict[str, int] = {}
    for p in inv.projects.values():
        for s in p.skills:
            df_skill[s] = df_skill.get(s, 0) + 1
        for t in p.topics:
            df_topic[t] = df_topic.get(t, 0) + 1

    scores: dict[str, tuple[float, list[str]]] = {}
    for p in inv.projects.values():
        total = 0.0
        matched: list[str] = []
        for s in p.skills:
            sc = match.score("skill", s)
            if sc:
                total += sc * math.log(1 + n / df_skill[s])
                matched.append(s)
        for t in p.topics:
            sc = match.score("topic", t)
            if sc:
                total += sc * math.log(1 + n / df_topic[t])
                matched.append(f"#{t}")
        scores[p.id] = (round(total, 3), matched)
    return scores


def _bullet_idf(inv: Inventory) -> dict[str, float]:
    """IDF of each tag across every tagged bullet, so common tags count for less."""
    cached = getattr(inv, "_bullet_idf_cache", None)
    if cached is not None:
        return cached
    bags = [tags for p in inv.projects.values() for tags in p.bullet_tags]
    bags += list(inv.experience_tags.values())
    df: dict[str, int] = {}
    for tags in bags:
        for t in set(tags):
            df[t] = df.get(t, 0) + 1
    n = max(len(bags), 1)
    idf = {t: math.log(1 + n / c) for t, c in df.items()}
    inv._bullet_idf_cache = idf
    return idf


def tag_score(inv: Inventory, tags: tuple[str, ...], match: JDMatch) -> float:
    """JD score of a bullet's tags (skill or topic names), IDF-weighted across bullets."""
    idf = _bullet_idf(inv)
    return sum(match.score("skill" if t in inv.skills else "topic", t) * idf.get(t, 1.0) for t in tags)


def choose_bullets(inv: Inventory, pid: str, n: int, match: JDMatch) -> tuple[list[int], str]:
    """Pick n of the project's 4 bullets. The first (the project summary) always stays;
    the rest go to the bullets whose tags best match the JD. Ties, and projects without
    bullet_tags, fall back to the hand-picked bullets_n. Shown in bullets_4 order."""
    p = inv.projects[pid]
    pool = list(p.bullets[4])
    default = [pool.index(b) for b in p.bullets[n]]
    if n >= len(pool) or not p.bullet_tags:
        return sorted(default), "default"
    scores = {i: tag_score(inv, p.bullet_tags[i], match) for i in range(len(pool))}
    rest = sorted(range(1, len(pool)), key=lambda i: (-scores[i], i not in default, i))
    picked = sorted([0] + rest[: n - 1])
    reason = "default" if picked == sorted(default) else "JD match"
    return picked, reason


# Two project scores count as a near-tie when within this share of the higher one
# (or within NEAR_TIE_ABS, which also makes "no JD overlap at all" one big tie).
NEAR_TIE_RATIO = 0.10
NEAR_TIE_ABS = 0.5
ORDERS = ("relevance", "recent")


def recency_key(inv: Inventory, pid: str) -> tuple:
    """Live sites first, then the most recent end date, then the priority list."""
    p = inv.projects[pid]
    prio = inv.priority.index(pid)
    return (not p.is_live, -(p.end_ordinal or 0), prio)


def _rank(inv: Inventory, scores: dict[str, tuple[float, list[str]]]) -> list[str]:
    """Best JD match first. Near-ties are broken by recency_key instead of raw score,
    so a live or newer project wins over one that scored a hair higher."""
    by_score = sorted(inv.projects, key=lambda pid: (-scores[pid][0], inv.priority.index(pid)))
    out: list[str] = []
    i = 0
    while i < len(by_score):
        lead = scores[by_score[i]][0]
        band = max(NEAR_TIE_ABS, NEAR_TIE_RATIO * lead)
        j = i
        while j < len(by_score) and lead - scores[by_score[j]][0] <= band:
            j += 1
        out.extend(sorted(by_score[i:j], key=lambda pid: recency_key(inv, pid)))
        i = j
    return out


def choose_projects(inv: Inventory, match: JDMatch, pins: list[str],
                    count: int | None = None, exclude: list[str] | None = None,
                    order: str = "relevance") -> list[ProjectChoice]:
    if order not in ORDERS:
        raise SelectionError(f"Order must be one of {', '.join(ORDERS)}, got '{order}'")
    exclude = list(exclude or [])
    clash = [p for p in pins if p in exclude]
    if clash:
        raise SelectionError(f"Projects both pinned and excluded: {', '.join(clash)}")
    if len(inv.projects) - len(exclude) < 2:
        raise SelectionError("Excluding that many projects leaves fewer than 2 to show")
    scores = score_projects(inv, match)
    if count is not None and count not in LAYOUTS:
        raise SelectionError("Project count must be 2 or 3")
    if count is None and len(pins) >= 2:
        count = len(pins)
    if count is not None and len(pins) > count:
        raise SelectionError(f"{len(pins)} projects pinned but count is {count}")

    ranked = [pid for pid in _rank(inv, scores) if pid not in pins and pid not in exclude]
    if count is None:
        filler = ranked[: 3 - len(pins)]
        count = len(pins) + len(filler)
    else:
        filler = ranked[: count - len(pins)]

    chosen = pins + filler
    # Pins keep the user's order; auto picks are already best-first.
    layout = LAYOUTS[count]
    out: list[ProjectChoice] = []
    for pid, n_bullets in zip(chosen, layout):
        sc, matched = scores[pid]
        if pid in pins:
            reason = "pinned"
        elif sc > 0:
            reason = "best JD match"
        else:
            reason = "no JD overlap (live/newest first)"
        idx, b_reason = choose_bullets(inv, pid, n_bullets, match)
        out.append(ProjectChoice(id=pid, bullets=n_bullets, score=sc, reason=reason, matched=matched,
                                 bullet_indices=idx, bullet_reason=b_reason))
    if order == "recent":
        # Same projects and bullet counts (the best match keeps the most bullets);
        # only the display order changes to newest first.
        out.sort(key=lambda c: (-(inv.projects[c.id].end_ordinal or 0), inv.priority.index(c.id)))
    return out


def choose_skills(inv: Inventory, match: JDMatch, pins: list[str],
                  strict_pins: bool = True, exclude: list[str] | None = None,
                  ) -> tuple[dict[str, list[SkillChoice]], list[tuple[str, str]]]:
    excluded = set(exclude or [])
    clash = [p for p in pins if p in excluded]
    if clash:
        raise SelectionError(f"Skills both pinned and excluded: {', '.join(clash)}")
    rows: dict[str, list[SkillChoice]] = {}
    dropped: list[tuple[str, str]] = []

    for rid, row in inv.rows.items():
        chosen: list[SkillChoice] = []
        names: set[str] = set()

        def length_with(name: str) -> int:
            return len(", ".join([c.name for c in chosen] + [name]))

        def take(name: str, reason: str, must: bool = False) -> None:
            if name in names or name in excluded:
                return
            if length_with(name) > row.max_chars:
                if must:
                    raise SelectionError(
                        f"Pinned skills don't fit on the '{row.label}' line "
                        f"(max {row.max_chars} characters): {', '.join([c.name for c in chosen] + [name])}")
                if reason != "default":
                    dropped.append((name, f"no room on {row.label} line"))
                return
            chosen.append(SkillChoice(name, reason))
            names.add(name)

        for name in pins:
            if inv.skills[name].row == rid:
                take(name, "pinned", must=strict_pins)
        for name in row.always:
            take(name, "always")
        default_pos = {n: i for i, n in enumerate(row.default)}
        jd_hits = [h for h in match.skills.values() if inv.skills[h.name].row == rid]
        jd_hits.sort(key=lambda h: (-h.score, default_pos.get(h.name, 99), h.name))
        for h in jd_hits:
            take(h.name, "jd")
        for name in row.default:
            take(name, "default")

        # Display order: pins, then JD matches by score, then the rest in the row's
        # default order. With no pins and no JD this is exactly the default line.
        jd_rank = {h.name: i for i, h in enumerate(jd_hits)}
        pin_rank = {n: i for i, n in enumerate(pins)}

        def display_key(c: SkillChoice) -> tuple:
            if c.name in pin_rank:
                return (0, pin_rank[c.name])
            if c.name in jd_rank:
                return (1, jd_rank[c.name])
            return (2, default_pos.get(c.name, 99))

        rows[rid] = sorted(chosen, key=display_key)
    return rows, dropped


def choose_track(inv: Inventory, match: JDMatch, explicit: str | None, title: str | None) -> tuple[str, str]:
    if explicit:
        t = normalize_track(explicit)
        if t not in TRACKS:
            raise SelectionError(f"Unknown track '{explicit}'. Use ai or ds.")
        return t, "set by you"
    if title:
        tl = title.lower()
        if "data scien" in tl or "analyst" in tl or "analytics" in tl:
            return "DATA_SCIENCE", f"title '{title}'"
        if any(k in tl for k in ("engineer", "developer", "swe")):
            return "AI_ENGINEERING", f"title '{title}'"
    ds = sum(match.score("topic", t) for t in inv.data_science_topics)
    other = sum(h.score for name, h in match.topics.items() if name not in inv.data_science_topics)
    if ds > other and ds > 0:
        return "DATA_SCIENCE", f"JD leans statistics/analytics ({ds:.1f} vs {other:.1f})"
    return "AI_ENGINEERING", "default" if ds == other == 0 else f"JD leans engineering ({other:.1f} vs {ds:.1f})"


def normalize_track(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().upper()
    if cleaned in ("AI", "AI_ENGINEERING", "AI_ENG", "SWE_ML", "ML", "SWE"):
        return "AI_ENGINEERING"
    if cleaned in ("DS", "DATA_SCIENCE", "DATA", "ANALYTICS"):
        return "DATA_SCIENCE"
    return cleaned


# ── orchestration ──────────────────────────────────────────────────────────

def plan_resume(
    inv: Inventory,
    jd_text: str | None = None,
    project_pins: list[str] | None = None,
    skill_pins: list[str] | None = None,
    track: str | None = None,
    title: str | None = None,
    project_count: int | None = None,
    strict: bool = True,
    order: str = "relevance",
    exclude_projects: list[str] | None = None,
    exclude_skills: list[str] | None = None,
) -> ResumePlan:
    """Decide everything that goes on the resume. Pure function of its inputs."""
    notes: list[str] = []
    match = JDMatcher(inv).match(jd_text or "")
    projects = resolve_project_pins(inv, project_pins, strict=strict, notes=notes)
    skills = resolve_skill_pins(inv, skill_pins, strict=strict, notes=notes)
    ex_projects = resolve_project_pins(inv, exclude_projects, strict=strict, notes=notes, limit=None)
    ex_skills = resolve_skill_pins(inv, exclude_skills, strict=strict, notes=notes)

    chosen_projects = choose_projects(inv, match, projects, project_count, exclude=ex_projects,
                                      order=(order or "relevance").strip().lower())
    rows, dropped = choose_skills(inv, match, skills, strict_pins=strict, exclude=ex_skills)
    resolved_track, track_reason = choose_track(inv, match, track, title)
    scores = {pid: s for pid, (s, _) in score_projects(inv, match).items()}

    if match.empty and jd_text and jd_text.strip():
        notes.append("The JD mentioned nothing from the inventory; using defaults.")

    return ResumePlan(
        track=resolved_track,
        track_reason=track_reason,
        projects=chosen_projects,
        skills=rows,
        match=match,
        project_scores=scores,
        dropped_skills=dropped,
        notes=notes,
        excluded_projects=ex_projects,
        excluded_skills=ex_skills,
    )
