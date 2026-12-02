"""
src/ai_tailor/doctor.py
-----------------------
Health check for your resume configuration. Run it after editing any config file:

    ./manual.sh check          (or: python -m src.ai_tailor.doctor)

It checks, in order:
  1. config/skills.yaml, projects.yaml and experience.yaml load and agree with each other
  2. the base resume has every slot the builder fills
  3. every project header and bullet renders on exactly one line (needs Playwright)
  4. every project fits on one page in every slot of the 3-project layout (needs Playwright)
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

from src.ai_tailor.inventory import ROW_IDS, Inventory, InventoryError, load_inventory

_ROOT = Path(__file__).resolve().parent.parent.parent
REQUIRED_SLOTS = (*ROW_IDS, "SKILLS_CERT", "PROJECTS_START")


def base_resume_path() -> Path:
    personal = _ROOT / "data" / "base_resumes" / "base_master.md"
    return personal if personal.exists() else _ROOT / "data" / "base_resumes" / "template_master.md"


def missing_slots(base_content: str) -> list[str]:
    return [s for s in REQUIRED_SLOTS if not re.search(rf"<!--\s*ID:\s*{s}\s*-->", base_content)]


def unknown_experience_ids(inv: Inventory, base_content: str) -> list[str]:
    """experience.yaml entries whose bullet ID isn't in the base resume (likely a typo)."""
    present = set(re.findall(r"<!--\s*ID:\s*([A-Z0-9_]+)\s*-->", base_content))
    return sorted(set(inv.experience_tags) - present)


def wrapped_lines(inv: Inventory) -> list[str]:
    """Project headers/bullets that take more than one line in the resume template's CSS."""
    from playwright.sync_api import sync_playwright

    css = (_ROOT / "templates" / "resume_template.html").read_text(encoding="utf-8")
    css = css.split("<style>")[1].split("</style>")[0]
    body = "".join(
        f'<div class="p" data-id="{p.id}">{p.header}<ul>'
        + "".join(f"<li>{b}</li>" for b in p.bullets[4]) + "</ul></div>"
        for p in inv.projects.values()
    )
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.set_viewport_size({"width": 717, "height": 1100})
        page.emulate_media(media="print")
        page.set_content(f"<html><head><style>{css}</style></head><body>{body}</body></html>")
        rows = page.evaluate("""() => [...document.querySelectorAll('.p')].map(d => [d.dataset.id,
            d.querySelector('.row').getBoundingClientRect().height,
            [...d.querySelectorAll('li')].map(l => l.getBoundingClientRect().height)])""")
        browser.close()
    line = min(h for _, _, hs in rows for h in hs) if rows else 0
    out = []
    for pid, header_h, heights in rows:
        if header_h > line * 1.5:
            out.append(f"{pid} header")
        out += [f"{pid} bullet {i + 1}" for i, h in enumerate(heights) if h > line * 1.5]
    return out


def overflowing_layouts(inv: Inventory, base_content: str) -> list[tuple[str, ...]]:
    """Render each project in each slot of the 3-project layout; return trios that spill to page 2."""
    from src.ai_tailor.builder import build_resume
    from src.ai_tailor.selector import plan_resume
    from src.renderer.pdf_generator import render_to_pdf

    ids = list(inv.projects)
    if len(ids) < 3:
        return []
    trios = {tuple(ids[(i + k) % len(ids)] for k in range(3)) for i in range(len(ids))}
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for trio in sorted(trios):
            plan = plan_resume(inv, "", project_pins=list(trio))
            html = build_resume(base_content, plan, inv)
            if not render_to_pdf(html, str(Path(tmp) / "check.pdf")):
                bad.append(trio)
    return bad


def run(render: bool = True) -> int:
    """Print a report; return the number of problems found."""
    problems = 0

    def say(ok: bool, msg: str) -> None:
        nonlocal problems
        print(("  OK    " if ok else "  FIX   ") + msg)
        problems += 0 if ok else 1

    print("AutoTailor config check\n")
    try:
        inv = load_inventory()
    except InventoryError as exc:
        say(False, str(exc))
        return problems
    say(True, f"config loads: {len(inv.skills)} skills, {len(inv.projects)} projects, "
              f"{len(inv.experience_tags)} tagged experience bullets")

    base = base_resume_path()
    if not base.exists():
        say(False, f"no base resume at {base}")
        return problems
    content = base.read_text(encoding="utf-8")
    gone = missing_slots(content)
    say(not gone, f"base resume {base.name} has all slots" if not gone
        else f"base resume {base.name} is missing slots: {', '.join(gone)}")
    stray = unknown_experience_ids(inv, content)
    say(not stray, "experience.yaml IDs all exist in the base resume" if not stray
        else f"experience.yaml lists IDs not in the base resume: {', '.join(stray)}")

    if not render:
        return problems
    try:
        wrapped = wrapped_lines(inv)
    except Exception as exc:
        say(False, f"could not render (run: .venv/bin/python -m playwright install chromium): {exc}")
        return problems
    say(not wrapped, "every project header and bullet fits on one line" if not wrapped
        else f"these wrap to two lines, shorten them: {', '.join(wrapped)}")
    bad = overflowing_layouts(inv, content)
    say(not bad, "every project fits one page in every slot" if not bad
        else "these project combinations spill onto page 2: " + "; ".join(" + ".join(t) for t in bad))
    print("\nAll good." if problems == 0 else f"\n{problems} thing(s) to fix.")
    return problems


if __name__ == "__main__":
    sys.exit(1 if run(render="--no-render" not in sys.argv) else 0)
