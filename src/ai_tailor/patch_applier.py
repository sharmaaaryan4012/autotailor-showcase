"""
src/ai_tailor/patch_applier.py
------------------------------
Compatibility entry point used by the automated pipeline (src/main.py).

It used to append any LLM-extracted keyword to the Skills section. It now routes
through the deterministic engine (inventory -> selector -> builder), so:
  - extracted keywords only count if they map to a skill in config/skills.yaml;
    anything else is dropped and logged
  - LLM-suggested projects are treated as suggestions and validated against projects.yaml
  - the JD text, when passed, is matched deterministically like a manual run
"""

from __future__ import annotations

import logging
from pathlib import Path

from src.ai_tailor.builder import build_resume
from src.ai_tailor.inventory import default_inventory
from src.ai_tailor.selector import plan_resume

logger = logging.getLogger(__name__)


def apply_patch(
    base_md_path: str,
    extracted_keywords: list[str],
    selected_projects: list[str] | None = None,
    track: str = "AI_ENGINEERING",
    jd_text: str | None = None,
) -> str:
    path = Path(base_md_path)
    if not path.exists():
        raise FileNotFoundError(f"Base resume not found: {path.resolve()}")

    inv = default_inventory()
    plan = plan_resume(
        inv,
        jd_text=jd_text,
        project_pins=list(selected_projects or []),
        skill_pins=list(extracted_keywords or []),
        track=track if track in ("AI_ENGINEERING", "DATA_SCIENCE") else None,
        strict=False,
    )
    for note in plan.notes:
        logger.info(note)
    logger.info("Projects: %s", ", ".join(f"{c.id}({c.bullets})" for c in plan.projects))
    return build_resume(path.read_text(encoding="utf-8"), plan, inv)
