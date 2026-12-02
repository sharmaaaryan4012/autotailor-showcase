"""
src/main.py
-----------
Automated job watcher: find new roles, keep the best ones, tailor and send a resume for each.

Per run:
  1. Scrape      all enabled feeds (GitHub new-grad lists, SmartRecruiters, Raydar, and the
                 Greenhouse / Lever / Ashby boards in config/companies.yaml), de-duplicated
  2. Cheap gates excluded companies, already-seen, non-US, feed flags, ineligible titles
  3. Score       for the most promising (best title, freshest) up to --max-scored listings:
                 fetch the JD, apply the regex hard rejects (clearance, sponsorship, 3+ years,
                 PhD), then compute a rule-based fit score (src/filtering/fit.py). No LLM.
  4. Deliver     rank by fit; for the best ones above the cutoff, build the resume with the
                 deterministic engine, render, ATS-check, and post to Discord, up to
                 --max-delivered per run and --max-per-day per calendar day
  5. Persist     state + data/last_run_report.txt (per-source counts, rejections, shortlist)

Good listings that miss the cut because of the daily budget stay unseen and compete next run.

Run:
    ./run.sh help                 menu
    python -m src.main --dry-run  fetch + score + report, but send/save nothing
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import socket
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Global default socket timeout to prevent indefinite network hangs during sleep/network transitions
socket.setdefaulttimeout(45.0)

# ── Logging setup (must happen before any module imports that log at import-time)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("data/pipeline.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")

# ── Internal imports (after logging is configured) ─────────────────────────────
from src.scraper.adapters import (
    extract_page_text,
    fetch_all_sources,
    fetch_smartrecruiters_text,
    fetch_workable_text,
    resolve_apply_url,
)
from src.scraper.state_manager import StateManager
from src.scraper.ats_boards import fetch_greenhouse_text
from src.filtering.eligibility import (
    check_title_ineligibility,
    explain_eligibility,
    is_company_excluded,
    is_us_location,
)
from src.filtering.fit import FitResult, score_job, title_score
from src.renderer.pdf_generator import render_to_pdf
from src.delivery.discord_webhook import send_alert

# ── Config from environment ────────────────────────────────────────────────────
_DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
_RESUME_EXPORT_DIR   = os.getenv("RESUME_EXPORT_DIR", "")   # optional local sync dir
_MIN_FIT_SCORE       = int(os.getenv("MIN_FIT_SCORE", "60"))  # rule-based fit cutoff (0-100)

# ── Base resume paths (track → file) ──────────────────────────────────────────
def get_base_resume_path(track: str | None = None) -> Path:
    """
    Resolve base resume path.
    Always loads base_master.md, falling back to template_master.md.
    """
    personal = Path("data/base_resumes/base_master.md")
    if personal.exists():
        return personal
    template = Path("data/base_resumes/template_master.md")
    if template.exists():
        return template
    return personal

# Output directory for rendered PDFs
_OUTPUT_DIR = Path("data/output")


def _safe_filename(company: str, title: str) -> str:
    """Produce a filesystem-safe filename stem from company and title."""
    raw = f"{company}_{title}"
    safe = re.sub(r"[^\w\-]", "_", raw)
    safe = re.sub(r"_+", "_", safe).strip("_")
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"{safe[:80]}_{date_str}"


def _export_pdf(pdf_path: Path, track: str) -> None:
    """Copy a rendered PDF to the optional RESUME_EXPORT_DIR, organised by track."""
    if not _RESUME_EXPORT_DIR:
        return
    export_root = Path(_RESUME_EXPORT_DIR)
    track_dir = export_root / track.lower()
    try:
        track_dir.mkdir(parents=True, exist_ok=True)
        dest = track_dir / pdf_path.name
        shutil.copy2(pdf_path, dest)
        logger.info("Exported PDF to %s", dest)
    except OSError as exc:
        logger.warning("Could not export PDF to %s: %s", _RESUME_EXPORT_DIR, exc)


# ── Run bookkeeping ────────────────────────────────────────────────────────────

@dataclass
class Candidate:
    listing: object
    page_text: str = ""
    resolved_url: str = ""
    fit: FitResult | None = None
    eligibility: str = ""


class RunReport:
    """Counts per source and per reason, plus the ranked shortlist, for the end-of-run report."""

    def __init__(self) -> None:
        self.by_source: dict[str, Counter] = defaultdict(Counter)
        self.reasons: Counter = Counter()
        self.ranked: list[Candidate] = []
        self.delivered: list[Candidate] = []
        self.notes: list[str] = []

    def count(self, source: str, key: str, reason: str | None = None) -> None:
        self.by_source[source][key] += 1
        if reason:
            self.reasons[reason] += 1

    def render(self, dry_run: bool, threshold: int) -> str:
        lines = [f"AutoTailor run {datetime.now().strftime('%Y-%m-%d %H:%M')}"
                 + ("  [DRY RUN: nothing sent or saved]" if dry_run else ""), ""]
        cols = ["scraped", "new", "rejected", "scored", "delivered"]
        lines.append(f"{'source':<16}" + "".join(f"{c:>10}" for c in cols))
        for src in sorted(self.by_source):
            c = self.by_source[src]
            lines.append(f"{src:<16}" + "".join(f"{c[k]:>10}" for k in cols))
        lines.append("")
        if self.reasons:
            lines.append("Rejections:")
            for reason, n in self.reasons.most_common():
                lines.append(f"  {n:>4}  {reason}")
            lines.append("")
        lines.append(f"Shortlist (cutoff {threshold}):")
        if not self.ranked:
            lines.append("  nothing scored this run")
        for i, c in enumerate(self.ranked, 1):
            l = c.listing
            picked = "PICK" if dry_run else "SENT"
            mark = picked if c in self.delivered else ("    " if c.fit.score >= threshold else "low ")
            lines.append(f"  {i:>2}. {mark} {c.fit.score:>3}  {l.company} | {l.title}  [{l.source}, {l.age_label}]")
            lines.append(f"            {c.fit.summary()}")
            if c.fit.gaps:
                lines.append(f"            gaps: {', '.join(c.fit.gaps[:6])}")
        if self.notes:
            lines.append("")
            lines.extend(self.notes)
        return "\n".join(lines) + "\n"


# ── Pipeline ───────────────────────────────────────────────────────────────────

def run_pipeline(
    dry_run: bool = False,
    limit: int = 75,
    max_delivered: int = 7,
    source: str = "all",
    max_per_day: int = 14,
    max_scored: int = 40,
    min_fit: int | None = None,
    use_gemini: bool = False,
) -> None:
    """
    One run: scrape -> cheap filters -> fetch + score the most promising -> send the best.

    limit         new listings to consider (after dedup and cheap filters)
    max_scored    how many of those get their JD fetched and scored (JD fetch is the slow part)
    max_delivered resumes per run; max_per_day caps the calendar day across runs
    min_fit       fit cutoff (default MIN_FIT_SCORE env, else 60)
    use_gemini    also ask Gemini to classify (off by default; the rule-based score decides)
    """
    threshold = min_fit if min_fit is not None else _MIN_FIT_SCORE
    logger.info("=" * 60)
    logger.info("Pipeline starting  [dry_run=%s, limit=%d, max_scored=%d, max_delivered=%d, max_per_day=%d, "
                "min_fit=%d, source=%s, gemini=%s]",
                dry_run, limit, max_scored, max_delivered, max_per_day, threshold, source, use_gemini)
    logger.info("=" * 60)

    state = StateManager()
    state.prune_old_fingerprints()
    already_today = state.delivered_today()
    budget = max(0, min(max_delivered, max_per_day - already_today))
    logger.info("State: %d seen fingerprints, %d resumes sent today, budget this run: %d",
                state.seen_count, already_today, budget)

    report = RunReport()
    raw_listings = fetch_all_sources(max_listings_per_source=max(limit * 5, 80), selected_source=source)
    logger.info("Scraped %d deduplicated candidate listings across sources", len(raw_listings))

    # ── Phase 1: cheap filters (no network) ────────────────────────────────────
    pending: list[Candidate] = []
    for listing in raw_listings:
        src = listing.source
        report.count(src, "scraped")
        company, title, url = listing.company, listing.title, listing.apply_url

        excluded = is_company_excluded(company, url)
        if excluded:
            report.count(src, "rejected", f"excluded company ({excluded})")
            continue
        if not state.is_new(url, title, company):
            continue
        report.count(src, "new")
        if not is_us_location(listing.location, url):
            state.mark_rejected(url, title, company, "NON_US_LOCATION", listing.location)
            report.count(src, "rejected", "non-US location")
            continue
        if listing.hard_reject_hint:
            state.mark_rejected(url, title, company, "FLAG", str(listing.flags))
            report.count(src, "rejected", "feed flag (no sponsorship / citizenship)")
            continue
        bad_title = check_title_ineligibility(title)
        if bad_title:
            state.mark_rejected(url, title, company, bad_title.get("reason", "TITLE"), title)
            report.count(src, "rejected", f"title: {bad_title.get('label', bad_title.get('reason', 'ineligible'))}")
            continue
        pending.append(Candidate(listing=listing))
        if len(pending) >= limit:
            break

    # Most promising first: better title, then fresher.
    pending.sort(key=lambda c: (-title_score(c.listing.title), _age_sort_key(c.listing.age_label)))
    logger.info("%d new listings passed the cheap filters; scoring up to %d", len(pending), max_scored)

    # ── Phase 2: fetch JD, hard eligibility, fit score ─────────────────────────
    scored: list[Candidate] = []
    for cand in pending[:max_scored]:
        l = cand.listing
        logger.info("─" * 50)
        logger.info("Scoring: %s @ %s  [%s | %s]", l.title, l.company, l.source, l.age_label)
        try:
            text, resolved = _fetch_jd(l)
        except Exception as exc:
            logger.warning("  JD fetch crashed: %s", exc)
            text, resolved = "", l.apply_url
        if not text:
            logger.info("  → no JD text (will retry next run)")
            report.count(l.source, "rejected", "JD could not be loaded (retry next run)")
            continue
        cand.page_text = f"{l.title} at {l.company}\n\n{text}"
        cand.resolved_url = resolved

        elig = explain_eligibility(cand.page_text, title=l.title)
        cand.eligibility = elig["status"]
        if elig["status"] in ("HARD_REJECT", "INELIGIBLE"):
            reason = elig.get("reason") or elig["status"]
            logger.info("  → %s [%s] %r", elig["status"], elig.get("label"), elig.get("matched_pattern"))
            state.mark_rejected(l.apply_url, l.title, l.company, reason=reason,
                                matched_pattern=elig.get("matched_pattern"))
            report.count(l.source, "rejected", f"JD: {elig.get('label') or reason}")
            continue

        if use_gemini:
            if not _gemini_says_relevant(cand, state, report):
                continue

        cand.fit = score_job(l.title, cand.page_text)
        report.count(l.source, "scored")
        logger.info("  → %s", cand.fit.summary())
        scored.append(cand)

    if len(pending) > max_scored:
        report.notes.append(f"{len(pending) - max_scored} more new listings were left for the next run (max_scored={max_scored}).")

    # ── Phase 3: rank and deliver the best ─────────────────────────────────────
    scored.sort(key=lambda c: -c.fit.score)
    report.ranked = scored
    sent = 0
    for cand in scored:
        l = cand.listing
        if cand.fit.score < threshold:
            if not dry_run:
                state.mark_rejected(l.apply_url, l.title, l.company, reason="LOW_SCORE",
                                    matched_pattern=f"fit={cand.fit.score}")
            report.count(l.source, "rejected", f"fit below {threshold}")
            continue
        if sent >= budget:
            continue   # good but over today's budget: stays unseen, competes again next run
        if dry_run:
            report.delivered.append(cand)
            sent += 1
            continue
        if _tailor_and_send(cand, state):
            report.delivered.append(cand)
            report.count(l.source, "delivered")
            sent += 1
        time.sleep(1.0)

    if sent < budget and not dry_run:
        report.notes.append(f"Sent {sent} of a possible {budget}: not enough new listings scored {threshold}+.")

    if not dry_run:
        state.update_last_run()
        state.save()

    text = report.render(dry_run, threshold)
    try:
        Path("data/last_run_report.txt").write_text(text, encoding="utf-8")
    except OSError:
        pass
    logger.info("\n%s", text)
    logger.info("Run complete: %d sent (%d today in total)", sent if not dry_run else 0,
                already_today + (0 if dry_run else sent))


def _age_sort_key(age_label: str) -> float:
    m = re.match(r"(\d+)\s*([hd])", age_label or "")
    if not m:
        return 999.0
    n = float(m.group(1))
    return n / 24 if m.group(2) == "h" else n


def _fetch_jd(listing) -> tuple[str, str]:
    """Return (JD text, resolved apply URL). Empty text means it couldn't be loaded."""
    if listing.prefetched_text:
        return listing.prefetched_text, listing.apply_url
    details = listing.details_url or ""
    if "boards-api.greenhouse.io" in details:
        return fetch_greenhouse_text(details), listing.apply_url
    if "smartrecruiters.com" in details:
        text = fetch_smartrecruiters_text(details)
        if text:
            return text, listing.apply_url
    if "workable.com" in details:
        text = fetch_workable_text(details)
        if text:
            return text, listing.apply_url
    resolved = resolve_apply_url(listing.apply_url)
    return extract_page_text(resolved) or "", resolved


def _gemini_says_relevant(cand: Candidate, state: StateManager, report: RunReport) -> bool:
    """Optional extra gate (--gemini). Gemini never touches resume content."""
    from src.ai_tailor.gemini_client import generate_patch

    l = cand.listing
    try:
        patch = generate_patch(cand.page_text)
    except Exception as exc:
        logger.warning("  Gemini failed (%s); falling back to rules only", exc)
        return True
    if patch.track == "IRRELEVANT":
        state.mark_rejected(l.apply_url, l.title, l.company, reason="IRRELEVANT")
        report.count(l.source, "rejected", "Gemini: irrelevant")
        return False
    return True


def _tailor_and_send(cand: Candidate, state: StateManager) -> bool:
    """Build the resume with the deterministic engine, render, check, deliver."""
    from src.ai_tailor.builder import build_resume, format_report
    from src.ai_tailor.inventory import default_inventory
    from src.ai_tailor.selector import plan_resume
    from src.manual import run_ats_check

    l = cand.listing
    base = get_base_resume_path()
    if not base.exists():
        logger.error("  Base resume not found at %s", base)
        return False
    inv = default_inventory()
    try:
        plan = plan_resume(inv, jd_text=cand.page_text, title=l.title, strict=False)
        html = build_resume(base.read_text(encoding="utf-8"), plan, inv)
    except Exception as exc:
        logger.error("  Resume build failed: %s", exc)
        return False

    _OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = _OUTPUT_DIR / f"{_safe_filename(l.company, l.title)}.pdf"
    if not render_to_pdf(html, str(pdf_path)):
        logger.warning("  PDF render failed or overflowed (will retry next run)")
        return False

    resume_report = format_report(plan, inv, l.company, l.title)
    resume_report += f"\nJob fit: {cand.fit.summary()}\n"
    problems = run_ats_check(pdf_path, html, plan, inv)
    resume_report += ("\nATS read-back: PROBLEMS\n" + "\n".join(f"  - {p}" for p in problems) + "\n") if problems \
        else "\nATS read-back: every skill, project name and link is readable.\n"
    pdf_path.with_suffix(".report.txt").write_text(resume_report, encoding="utf-8")
    logger.info("  PDF: %s", pdf_path.name)
    _export_pdf(pdf_path, plan.track)

    if not _DISCORD_WEBHOOK_URL:
        logger.info("  DISCORD_WEBHOOK_URL not set; PDF saved locally only")
        state.mark_seen(l.apply_url, l.title, l.company)
        state.record_delivery(l.apply_url, l.title, l.company, cand.fit.score)
        return True

    f = cand.fit
    job_meta = {
        "company": l.company,
        "title": l.title,
        "location": l.location,
        "apply_url": cand.resolved_url or l.apply_url,
        "track": plan.track,
        "fit_score": f.score,
        "reasoning": f.summary(),
        "source_label": l.source,
        "age_label": l.age_label,
        "extra_fields": [
            ("Matched skills", ", ".join(f.matched_skills[:12]) or "none named in the JD"),
            ("Gaps (not on your resume)", ", ".join(f.gaps[:10]) or "none"),
            ("Projects used", ", ".join(inv.projects[c.id].display_name for c in plan.projects)),
        ] + ([("ATS check", "; ".join(problems)[:1000])] if problems else []),
    }
    if send_alert(job_meta, str(pdf_path), _DISCORD_WEBHOOK_URL):
        state.mark_seen(l.apply_url, l.title, l.company)
        state.record_delivery(l.apply_url, l.title, l.company, f.score)
        logger.info("  Delivered to Discord")
        return True
    logger.warning("  Discord delivery failed; NOT marking seen so the next run can retry")
    return False


# ── CLI entry point ────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Automated job watcher and resume tailoring pipeline")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch, filter and score, but render nothing, send nothing and save no state.")
    parser.add_argument("--limit", type=int, default=75, metavar="N",
                        help="New listings to consider per run (default 75).")
    parser.add_argument("--max-scored", type=int, default=40, metavar="N",
                        help="How many of those get their JD fetched and scored (default 40).")
    parser.add_argument("--max-delivered", type=int, default=7, metavar="N",
                        help="Resumes to send per run (default 7).")
    parser.add_argument("--max-per-day", type=int, default=14, metavar="N",
                        help="Resumes to send per calendar day across runs (default 14).")
    parser.add_argument("--min-fit", type=int, default=None, metavar="N",
                        help="Fit cutoff 0-100 (default: MIN_FIT_SCORE env, else 60).")
    parser.add_argument("--gemini", action="store_true",
                        help="Also ask Gemini to classify relevance (off by default).")
    parser.add_argument("--source", "-s", default="all",
                        choices=["all", "simplify", "speedyapply_ai", "zapply_ds", "smartrecruiters", "raydar",
                                 "company_boards", "greenhouse", "lever", "ashby"],
                        help="Target one feed (default: all).")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    Path("data").mkdir(exist_ok=True)
    run_pipeline(
        dry_run=args.dry_run,
        limit=args.limit,
        max_delivered=args.max_delivered,
        source=args.source,
        max_per_day=args.max_per_day,
        max_scored=args.max_scored,
        min_fit=args.min_fit,
        use_gemini=args.gemini,
    )
