"""
src/ai_tailor/builder.py
------------------------
Turns a ResumePlan into resume HTML by filling the base resume's marked slots:

  <!-- ID: SKILLS_LANG -->, <!-- ID: SKILLS_SWE -->, <!-- ID: SKILLS_AI_ML -->   skills lines
  <!-- ID: SKILLS_CERT -->                                                  certifications
  <!-- ID: PROJECTS_START -->                                               project blocks

Slots are replaced, never appended to. Every word placed comes verbatim from
config/skills.yaml or config/projects.yaml, and a final audit re-checks that.
"""

from __future__ import annotations

import html
import re

from src.ai_tailor.inventory import Inventory, ROW_IDS
from src.ai_tailor.selector import LAYOUTS, ResumePlan, tag_score

PROJECTS_MARKER = "<!-- ID: PROJECTS_START -->"


class BuildError(ValueError):
    """Raised when the base resume is missing a slot or the output fails the audit."""


def _slot_pattern(slot_id: str) -> re.Pattern:
    # <div><!-- ID: SKILLS_LANG --> Python, C++</div>
    return re.compile(rf"(<!--\s*ID:\s*{slot_id}\s*-->)[^<]*(</div>)", re.IGNORECASE)


def _fill_slot(content: str, slot_id: str, text: str) -> str:
    pattern = _slot_pattern(slot_id)
    if not pattern.search(content):
        raise BuildError(f"Base resume is missing the <!-- ID: {slot_id} --> slot")
    return pattern.sub(lambda m: f"{m.group(1)} {text}{m.group(2)}", content, count=1)


def projects_html(plan: ResumePlan, inv: Inventory) -> str:
    blocks = []
    for choice in plan.projects:
        p = inv.projects[choice.id]
        pool = p.bullets[4]
        idx = choice.bullet_indices or [pool.index(b) for b in p.bullets[choice.bullets]]
        items = "\n".join(f"  <li>{pool[i]}</li>" for i in idx)
        blocks.append(f"{p.header}\n<ul>\n{items}\n</ul>")
    return "\n".join(blocks)


_LI_RE = re.compile(r"[ \t]*<li><!--\s*ID:\s*(?P<id>[A-Z0-9_]+)\s*-->.*?</li>", re.DOTALL)


def _experience_section(content: str) -> tuple[int, int] | None:
    m = re.search(r"<h2>\s*Experience\s*</h2>(.*?)(?=\n<h2|\Z)", content, re.DOTALL | re.IGNORECASE)
    return (m.start(1), m.end(1)) if m else None


def reorder_experience(content: str, plan: ResumePlan, inv: Inventory) -> str:
    """Within each role, keep the first bullet first and move JD-relevant bullets up.
    Bullets are never added, removed or changed."""
    span = _experience_section(content)
    if not span or not inv.experience_tags:
        return content
    start, end = span
    section = content[start:end]

    def fix_list(m: re.Match) -> str:
        block = m.group(0)
        items = list(_LI_RE.finditer(block))
        if len(items) < 3:
            return block
        ids = [it.group("id") for it in items]
        scores = {i: tag_score(inv, inv.experience_tags.get(i, ()), plan.match) for i in ids}
        new_ids = [ids[0]] + sorted(ids[1:], key=lambda i: (-scores[i], ids.index(i)))
        if new_ids == ids:
            return block
        text = {it.group("id"): it.group(0) for it in items}
        first, last = items[0].start(), items[-1].end()
        plan.experience_moves.append(f"{' > '.join(ids)}  ->  {' > '.join(new_ids)}")
        return block[:first] + "\n".join(text[i] for i in new_ids) + block[last:]

    section = re.sub(r"<ul>.*?</ul>", fix_list, section, flags=re.DOTALL)
    return content[:start] + section + content[end:]


def build_resume(base_content: str, plan: ResumePlan, inv: Inventory) -> str:
    plan.experience_moves.clear()
    content = reorder_experience(base_content, plan, inv)
    for rid in ROW_IDS:
        content = _fill_slot(content, rid, html.escape(", ".join(c.name for c in plan.skills[rid]), quote=False))
    content = _fill_slot(content, "SKILLS_CERT", inv.certifications[plan.track])

    if PROJECTS_MARKER not in content:
        raise BuildError(f"Base resume is missing {PROJECTS_MARKER}")
    pattern = re.compile(rf"({re.escape(PROJECTS_MARKER)}).*?(?=\n<h2|\Z)", re.DOTALL)
    block = projects_html(plan, inv)
    content = pattern.sub(lambda m: f"{m.group(1)}\n{block}\n", content, count=1)

    audit(content, plan, inv, base_content)
    return content


def audit(content: str, plan: ResumePlan, inv: Inventory, base_content: str | None = None) -> None:
    """Re-read the built HTML and confirm nothing outside the inventory got in."""
    problems: list[str] = []
    if base_content is not None:
        before, after = _experience_section(base_content), _experience_section(content)
        if before and after:
            old = sorted(re.findall(r"<li>.*?</li>", base_content[before[0]:before[1]], re.DOTALL))
            new = sorted(re.findall(r"<li>.*?</li>", content[after[0]:after[1]], re.DOTALL))
            if old != new:
                problems.append("experience bullets changed (only reordering is allowed)")
    for rid in ROW_IDS:
        m = _slot_pattern(rid).search(content)
        text = html.unescape(re.sub(r"<!--.*?-->", "", m.group(0))).replace("</div>", "").strip()
        names = [s.strip() for s in text.split(",") if s.strip()]
        for name in names:
            if name not in inv.skills:
                problems.append(f"{rid}: '{name}' is not in the skills inventory")
            elif inv.skills[name].row != rid:
                problems.append(f"{rid}: '{name}' belongs on {inv.skills[name].row}")
        if len(", ".join(names)) > inv.rows[rid].max_chars:
            problems.append(f"{rid}: line is longer than {inv.rows[rid].max_chars} characters")
        if len(names) != len(set(names)):
            problems.append(f"{rid}: duplicate skills")

    section = content.split(PROJECTS_MARKER, 1)[1]
    section = re.split(r"\n<h2", section, maxsplit=1)[0]
    allowed = {b for p in inv.projects.values() for b in p.bullets[4]}
    for li in re.findall(r"<li>(.*?)</li>", section, re.DOTALL):
        if li.strip() not in allowed:
            problems.append(f"project bullet not in projects.yaml: {li.strip()[:80]}")
    expected = sum(LAYOUTS[len(plan.projects)])
    if len(re.findall(r"<li>", section)) != expected:
        problems.append(f"projects section must have exactly {expected} bullets")

    if problems:
        raise BuildError("Built resume failed the audit:\n  - " + "\n  - ".join(problems))


def format_report(plan: ResumePlan, inv: Inventory, company: str = "", title: str = "") -> str:
    """Plain-text explanation of every choice, saved next to the PDF."""
    lines: list[str] = []
    if company or title:
        lines.append(f"{company} | {title}".strip(" |"))
        lines.append("")
    lines.append(f"Track: {plan.track} ({plan.track_reason})")
    lines.append(f"Certifications: {inv.certifications[plan.track]}")
    lines.append("")
    lines.append("Projects:")
    for c in plan.projects:
        matched = f"  matched: {', '.join(c.matched)}" if c.matched else ""
        lines.append(f"  {c.id:<14} {c.bullets} bullets  score {c.score:>6.2f}  {c.reason}{matched}")
        if c.bullet_indices:
            lines.append(f"    bullets {', '.join(str(i + 1) for i in c.bullet_indices)} of 4 ({c.bullet_reason})")
    others = sorted(((s, pid) for pid, s in plan.project_scores.items()
                     if pid not in {c.id for c in plan.projects}), reverse=True)
    if others:
        lines.append("  not used: " + ", ".join(f"{pid} ({s:.2f})" for s, pid in others))
    lines.append("")
    lines.append("Skills:")
    for rid, row in inv.rows.items():
        text = ", ".join(c.name for c in plan.skills[rid])
        lines.append(f"  {row.label} ({len(text)}/{row.max_chars} chars): {text}")
        tagged = [f"{c.name} [{c.reason}]" for c in plan.skills[rid] if c.reason != "default"]
        if tagged:
            lines.append(f"    why: {', '.join(tagged)}")
    if plan.dropped_skills:
        lines.append("  left out: " + ", ".join(f"{n} ({why})" for n, why in plan.dropped_skills))
    if plan.excluded_skills:
        lines.append("  excluded by you: " + ", ".join(plan.excluded_skills))
    if plan.excluded_projects:
        lines.append("Projects excluded by you: " + ", ".join(plan.excluded_projects))
    lines.append("")
    if plan.experience_moves:
        lines.append("Experience bullets moved up for this JD:")
        lines.extend(f"  {m}" for m in plan.experience_moves)
        lines.append("")
    lines.append("Gaps (JD asks for these; they are not in your skills inventory):")
    if plan.match.gaps:
        gaps = sorted(plan.match.gaps.values(), key=lambda h: (-h.weight, h.name))
        label = {2.0: "required", 1.5: "responsibilities", 1.0: "mentioned / preferred"}
        for h in gaps:
            lines.append(f"  {h.name:<18} {label.get(h.weight, h.weight)}  \"{h.evidence_line}\"")
    else:
        lines.append("  none found")
    lines.append("")
    if plan.match.skills or plan.match.topics:
        lines.append("JD matches (score, from line):")
        hits = sorted([*plan.match.skills.values(), *plan.match.topics.values()], key=lambda h: (-h.score, h.name))
        for h in hits:
            label = h.name if h.kind == "skill" else f"#{h.name}"
            lines.append(f"  {label:<18} {h.score:>4.2f}  \"{h.evidence_line}\"")
    else:
        lines.append("JD matches: none")
    if plan.notes:
        lines.append("")
        lines.append("Notes:")
        lines.extend(f"  - {n}" for n in plan.notes)
    return "\n".join(lines) + "\n"
