"""
src/manual.py
-------------
Manual, on-demand resume tailoring.

The resume is built deterministically (no LLM):
  config/skills.yaml + config/projects.yaml  ->  jd_matcher  ->  selector  ->  builder  ->  PDF

You can pin exactly what you want:
  Projects: Sightline, LEDGERFLOW  (1 to 3 projects, IDs or names; the rest are auto-picked)
  Skills:   Swift, PyTorch, Go     (must be in config/skills.yaml; pinned skills go first)
  Exclude Projects / Exclude Skills: keep these off this resume

The only optional LLM call fills in Company/Role when those headers are blank, and
those values are used only for the file name and the Discord message. Pass --no-llm
to skip it.

Examples:
  ./manual.sh                                    # reads manual_input.txt
  ./manual.sh --dry-run                          # show picks and reasons, no PDF
  python -m src.manual --list                    # valid project IDs and skills
  python -m src.manual --batch jobs/ --no-discord  # one PDF + report per .txt in jobs/
  python -m src.manual -c Anthropic -t "Software Engineer" --jd-file jd.txt --projects sightline,ledgerflow
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
socket.setdefaulttimeout(45.0)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("manual_tailor")

from src.ai_tailor.builder import BuildError, build_resume, format_report
from src.ai_tailor.inventory import InventoryError, default_inventory
from src.ai_tailor.selector import SelectionError, plan_resume

_OUTPUT_DIR = Path("data/output")
DEFAULT_LOCATION = "Remote / Flexible"

# Header keys accepted at the top of manual_input.txt (case-insensitive).
_HEADER_KEYS = {
    "company": "company",
    "role": "title", "title": "title", "position": "title",
    "projects": "projects", "project": "projects",
    "skills": "skills", "keywords": "skills",
    "project count": "project_count", "count": "project_count",
    "order": "order", "project order": "order",
    "exclude projects": "exclude_projects", "exclude project": "exclude_projects",
    "exclude skills": "exclude_skills", "exclude skill": "exclude_skills",
    "track": "track",
    "url": "url", "link": "url",
    "location": "location",
}
_HEADER_RE = re.compile(r"^(" + "|".join(sorted(_HEADER_KEYS, key=len, reverse=True)) + r")\s*:\s*(.*)$", re.I)


_INLINE_META_RE = re.compile(r"^[#*_\s-]*(company|role|job title|title|position)[*_\s]*:[*_\s]*(.+?)\s*$", re.I)


def get_base_resume_path() -> Path:
    personal = Path("data/base_resumes/base_master.md")
    if personal.exists():
        return personal
    return Path("data/base_resumes/template_master.md")


def _split_list(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in re.split(r"[,;]", value) if v.strip()]


def _safe_filename(company: str, title: str) -> str:
    raw = f"{company}_{title}"
    safe = re.sub(r"[^\w\-]", "_", raw)
    safe = re.sub(r"_+", "_", safe).strip("_")
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"{safe[:80]}_{date_str}"


def infer_company_and_title(jd_text: str) -> tuple[str, str]:
    """Optional Gemini call to name the file. Never affects resume content."""
    try:
        from google import genai
        from google.genai import types
        from pydantic import BaseModel

        class JobMeta(BaseModel):
            company: str
            title: str

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return "Company", "Job Role"

        client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=20000))
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=jd_text[:4000],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=JobMeta.model_json_schema(),
                system_instruction=(
                    "Extract the exact company name and job title from the job posting text. "
                    "Return ONLY valid JSON with keys 'company' and 'title'."
                ),
                temperature=0.1,
            ),
        )
        res = json.loads(resp.text)
        comp = res.get("company", "").strip() or "Company"
        title = res.get("title", "").strip() or "Job Role"
        logger.info("Inferred from JD (file name only): Company='%s', Title='%s'", comp, title)
        return comp, title
    except Exception as exc:
        logger.warning("Could not infer company/title via Gemini: %s. Using default names.", exc)
        return "Company", "Job Role"


def parse_input_text(raw_text: str) -> dict:
    """
    Parse manual input: optional 'Key: value' headers, then the JD.
    Headers end at a '---' line, or at the first line that isn't a header.
    """
    raw_text = raw_text.strip()
    data: dict = {
        "company": None, "title": None, "projects": [], "skills": [], "project_count": None, "order": None,
        "exclude_projects": [], "exclude_skills": [],
        "track": None, "url": None, "location": DEFAULT_LOCATION, "jd_text": "",
    }

    parts = re.split(r"^---+\s*$", raw_text, maxsplit=1, flags=re.MULTILINE)
    if len(parts) == 2:
        header_lines, body = parts[0].splitlines(), parts[1]
    else:
        header_lines, body_lines, in_header = [], [], True
        for line in raw_text.splitlines():
            clean = line.strip()
            if in_header and (clean.startswith("#") or not clean):
                continue
            if in_header and _HEADER_RE.match(clean):
                header_lines.append(clean)
            else:
                in_header = False
                body_lines.append(line)
        body = "\n".join(body_lines)

    for line in header_lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _HEADER_RE.match(line)
        if not m:
            continue
        key = _HEADER_KEYS[m.group(1).lower()]
        val = m.group(2).strip()
        if not val:
            continue
        if key in ("projects", "skills", "exclude_projects", "exclude_skills"):
            data[key].extend(_split_list(val))
        elif key == "project_count":
            if val not in ("2", "3"):
                raise ValueError(f"Project count must be 2 or 3, got '{val}'")
            data[key] = int(val)
        else:
            data[key] = val

    body = body.strip()
    if body.startswith("[Paste job description"):
        body = ""
    data["jd_text"] = body

    # Pasted JDs often say "**Company:** X" / "Role: Y" near the top; use those before any LLM.
    for line in body.splitlines()[:40]:
        m = _INLINE_META_RE.match(line.strip())
        if m:
            key = "company" if m.group(1).lower() == "company" else "title"
            data[key] = data[key] or m.group(2).strip(" *_")
    return data


def parse_input_file(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path.resolve()}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"Input file '{path.name}' is empty. Paste a job description into it.")
    return parse_input_text(text)


def tailor_manual(
    company: str,
    title: str,
    jd_text: str | None = None,
    projects: list[str] | None = None,
    skills: list[str] | None = None,
    project_count: int | None = None,
    order: str | None = None,
    exclude_projects: list[str] | None = None,
    exclude_skills: list[str] | None = None,
    track: str | None = None,
    apply_url: str | None = None,
    location: str | None = DEFAULT_LOCATION,
    deliver_discord: bool = True,
    output_path: str | None = None,
    dry_run: bool = False,
) -> Path | None:
    inv = default_inventory()
    plan = plan_resume(
        inv,
        jd_text=jd_text,
        project_pins=projects,
        skill_pins=skills,
        track=track,
        title=title,
        project_count=project_count,
        order=order or "relevance",
        strict=True,
        exclude_projects=exclude_projects,
        exclude_skills=exclude_skills,
    )
    base_path = get_base_resume_path()
    if not base_path.exists():
        raise FileNotFoundError(f"Base resume not found at {base_path}")
    content = build_resume(base_path.read_text(encoding="utf-8"), plan, inv)
    report = format_report(plan, inv, company, title)

    print("\n" + report)
    if dry_run:
        print("[Dry run] No PDF rendered.")
        return None

    from src.renderer.pdf_generator import render_to_pdf

    _OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    dest_pdf = Path(output_path) if output_path else _OUTPUT_DIR / f"{_safe_filename(company, title)}.pdf"
    logger.info("Rendering PDF to: %s", dest_pdf)
    if not render_to_pdf(content, str(dest_pdf)):
        raise RuntimeError(f"PDF rendering failed or went over 1 page for {dest_pdf.name}")

    ats_problems = run_ats_check(dest_pdf, content, plan, inv)
    if ats_problems:
        logger.warning("ATS read-back found problems: %s", "; ".join(ats_problems))
        report += "\nATS read-back: PROBLEMS\n" + "\n".join(f"  - {p}" for p in ats_problems) + "\n"
    else:
        logger.info("ATS read-back OK: every skill, project name and link is readable.")
        report += "\nATS read-back: every skill, project name and link is readable.\n"
    dest_pdf.with_suffix(".report.txt").write_text(report, encoding="utf-8")
    logger.info("PDF validated (1 page). Report: %s", dest_pdf.with_suffix(".report.txt"))

    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "")
    if deliver_discord and webhook_url:
        from src.delivery.discord_webhook import send_alert

        summary = (
            "Projects: " + ", ".join(c.id for c in plan.projects)
            + " · JD skills: " + (", ".join(sorted(plan.match.skills)) or "none")
        )
        job_meta = {
            "company": company,
            "title": title,
            "location": location or "Remote",
            "apply_url": apply_url or "",
            "track": plan.track,
            "fit_score": 100,
            "reasoning": f"Manual run · {summary}",
        }
        if send_alert(job_meta, str(dest_pdf), webhook_url):
            logger.info("Discord notification delivered with PDF attachment.")
        else:
            logger.warning("Discord delivery failed (PDF still saved locally).")
    elif deliver_discord:
        logger.warning("DISCORD_WEBHOOK_URL not set; skipped Discord.")
    return dest_pdf


def run_ats_check(pdf_path: Path, content: str, plan, inv) -> list[str]:
    """Read the PDF back as an ATS would and confirm the tailored parts survived."""
    from src.renderer.ats_check import check_pdf

    expected = [c.name for row in plan.skills.values() for c in row]
    expected += [inv.projects[c.id].display_name for c in plan.projects]
    links = [h for h in re.findall(r'href="([^"]+)"', content) if "{{" not in h and "{%" not in h]
    return check_pdf(pdf_path, expected, links)


def print_inventory() -> None:
    inv = default_inventory()
    print("Projects (use the ID or the name in 'Projects:'):")
    for pid in inv.priority:
        p = inv.projects[pid]
        print(f"  {pid:<14} {p.display_name:<36} {', '.join(p.skills)}")
    print("\nSkills (use in 'Skills:'; aliases work too):")
    for rid, row in inv.rows.items():
        names = [s.name for s in inv.skills.values() if s.row == rid]
        print(f"  {row.label}: {', '.join(names)}")
    print("\nTo add a skill, put it in config/skills.yaml with the project or job that backs it up.")


# ── CLI ──────────────────────────────────────────────────────────────────────

def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AutoTailor manual: deterministic resume tailoring")
    parser.add_argument("--from-file", nargs="?", const="manual_input.txt",
                        help="Input file with headers and JD (default: manual_input.txt)")
    parser.add_argument("-c", "--company", help="Company name")
    parser.add_argument("-t", "--title", help="Job title")
    parser.add_argument("-p", "--projects", help="Comma-separated projects to pin (IDs or names), 1 to 3")
    parser.add_argument("-s", "--skills", "-k", "--keywords", dest="skills",
                        help="Comma-separated skills to pin (must be in config/skills.yaml)")
    parser.add_argument("--order", choices=["relevance", "recent"],
                        help="Project order: relevance (best match first, default) or recent (newest first)")
    parser.add_argument("--exclude-projects", help="Comma-separated projects to keep off the resume")
    parser.add_argument("--exclude-skills", help="Comma-separated skills to keep off the resume")
    parser.add_argument("--batch", type=Path, metavar="DIR",
                        help="Tailor every .txt file in DIR (same format as manual_input.txt)")
    parser.add_argument("--project-count", type=int, choices=[2, 3],
                        help="Force 2 projects (4+4 bullets) or 3 (4+3+2, the default)")
    parser.add_argument("--track", choices=["ai", "ds", "AI_ENGINEERING", "DATA_SCIENCE"],
                        help="Track (only changes the certifications line)")
    parser.add_argument("--jd", help="Job description text")
    parser.add_argument("--jd-file", type=Path, help="File containing the job description")
    parser.add_argument("--url", help="Apply URL for the Discord message")
    parser.add_argument("--location", help="Location for the Discord message")
    parser.add_argument("--no-discord", action="store_true", help="Don't post to Discord")
    parser.add_argument("--no-llm", action="store_true", help="Never call Gemini, even to name the file")
    parser.add_argument("--dry-run", action="store_true", help="Print picks and reasons without rendering")
    parser.add_argument("--list", action="store_true", help="List valid project IDs and skills, then exit")
    parser.add_argument("-o", "--output", help="Custom output PDF path")
    return parser.parse_args(argv)


def _run_one(parsed: dict, args: argparse.Namespace, output_path: str | None) -> Path | None:
    """Merge CLI flags with parsed input and tailor one resume."""
    company = args.company or parsed["company"]
    title = args.title or parsed["title"]
    jd_text = parsed["jd_text"]
    if args.jd:
        jd_text = args.jd
    if args.jd_file:
        if not args.jd_file.exists():
            raise ValueError(f"JD file not found: {args.jd_file}")
        jd_text = args.jd_file.read_text(encoding="utf-8")
    merge = lambda flag, key: list(dict.fromkeys(_split_list(flag) + parsed[key]))
    projects = merge(args.projects, "projects")
    skills = merge(args.skills, "skills")

    if not jd_text.strip() and not projects and not skills:
        print("[AutoTailor] No job description and nothing pinned; building the default resume.")

    if (not company or not title) and jd_text.strip() and not args.no_llm:
        inferred_company, inferred_title = infer_company_and_title(jd_text)
        company = company or inferred_company
        title = title or inferred_title

    return tailor_manual(
        company=company or "Company",
        title=title or "Job Role",
        jd_text=jd_text,
        projects=projects,
        skills=skills,
        project_count=args.project_count or parsed["project_count"],
        order=args.order or parsed["order"],
        exclude_projects=merge(args.exclude_projects, "exclude_projects"),
        exclude_skills=merge(args.exclude_skills, "exclude_skills"),
        track=args.track or parsed["track"],
        apply_url=args.url or parsed["url"],
        location=args.location or parsed["location"],
        deliver_discord=not args.no_discord and not args.dry_run,
        output_path=output_path,
        dry_run=args.dry_run,
    )


def _run_batch(args: argparse.Namespace) -> None:
    folder = args.batch
    files = sorted(p for p in folder.glob("*.txt") if p.is_file()) if folder.is_dir() else []
    if not files:
        print(f"[AutoTailor] No .txt files found in {folder}", file=sys.stderr)
        sys.exit(1)
    results: list[tuple[str, str]] = []
    for f in files:
        print(f"\n========== {f.name} ==========")
        try:
            pdf = _run_one(parse_input_file(f), args, None)
            results.append((f.name, str(pdf) if pdf else "dry run"))
        except Exception as exc:  # keep going; report at the end
            logger.error("%s failed: %s", f.name, exc)
            results.append((f.name, f"FAILED: {exc}".splitlines()[0]))
    print("\nBatch summary:")
    for name, outcome in results:
        print(f"  {name:<40} {outcome}")
    if any(o.startswith("FAILED") for _, o in results):
        sys.exit(2)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    if args.list:
        print_inventory()
        return
    if args.batch:
        if args.output:
            print("--output can't be used with --batch", file=sys.stderr)
            sys.exit(1)
        _run_batch(args)
        return

    use_file = args.from_file or not (args.company or args.title or args.jd or args.jd_file)
    if use_file:
        file_path = Path(args.from_file or "manual_input.txt")
        if not file_path.exists():
            print(f"[AutoTailor] Input file '{file_path}' not found. Paste a job description into it "
                  f"and run ./manual.sh again.", file=sys.stderr)
            sys.exit(1)
        parsed = parse_input_file(file_path)
    else:
        parsed = parse_input_text("")

    try:
        pdf_path = _run_one(parsed, args, args.output)
    except (SelectionError, InventoryError, BuildError, ValueError) as exc:
        print(f"\n[AutoTailor] {exc}", file=sys.stderr)
        sys.exit(2)
    except Exception as exc:
        logger.error("Tailoring failed: %s", exc, exc_info=True)
        sys.exit(1)
    if pdf_path:
        print(f"\n[Success] Resume written to: {pdf_path.resolve()}")


if __name__ == "__main__":
    main()
