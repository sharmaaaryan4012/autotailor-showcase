"""
src/scraper/ats_boards.py
-------------------------
Reads company job boards directly from the public Greenhouse, Lever and Ashby APIs
for the companies in config/companies.yaml. No login, no browser, no LLM.

Lever and Ashby return the full job description with the list, so those listings
arrive with `prefetched_text`. Greenhouse lists are fetched without content (some
boards have thousands of jobs) and the description is fetched per job later via
`details_url` (see fetch_greenhouse_text).
"""

from __future__ import annotations

import concurrent.futures as cf
import html
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

from src.filtering.eligibility import check_title_ineligibility, is_us_location

logger = logging.getLogger(__name__)

_COMPANIES_PATH = Path(__file__).resolve().parents[2] / "config" / "companies.yaml"
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; job-watcher)"}
_TIMEOUT = 30

# Technical roles this pipeline targets. Seniority, PhD, research, non-tech and
# intern titles are removed separately by check_title_ineligibility.
_TARGET_TITLE_RE = re.compile(
    r"\b(?:machine\s+learning|ml|mlops|ai|artificial\s+intelligence|llm|deep\s+learning|nlp|"
    r"computer\s+vision|data\s+scien\w*|data\s+engineer\w*|software\s+(?:engineer|developer)|"
    r"swe|sde|backend|back[\s-]end|full[\s-]?stack|platform\s+engineer|infrastructure\s+engineer|"
    r"forward\s+deployed|applied\s+(?:ai|ml)|inference|member\s+of\s+technical\s+staff)\b",
    re.IGNORECASE,
)


_NOT_TARGET_TITLE_RE = re.compile(
    r"\b(?:interns?|internships?|co-?op|apprentice\w*|student|contract|sourcer|recruit\w*|community|"
    r"evangelist|advocate|solutions?\s+(?:architect|consultant)|sales|account\s+executive|"
    r"technical\s+writer|support\s+engineer)\b",
    re.IGNORECASE,
)


def is_target_title(title: str) -> bool:
    return (bool(_TARGET_TITLE_RE.search(title))
            and not _NOT_TARGET_TITLE_RE.search(title)
            and check_title_ineligibility(title) is None)


def _age_days(ts: str | int | float | None) -> float | None:
    if ts is None or ts == "":
        return None
    try:
        if isinstance(ts, (int, float)):
            dt = datetime.fromtimestamp(ts / 1000.0, tz=timezone.utc)   # Lever: epoch ms
        else:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)


def _age_label(days: float) -> str:
    return f"{int(days)}d" if days >= 1 else f"{max(1, int(days * 24))}h"


def html_to_text(raw: str) -> str:
    text = html.unescape(raw or "")
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def load_companies(path: Path = _COMPANIES_PATH) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {ats: {str(k): str(v) for k, v in (data.get(ats) or {}).items()}
            for ats in ("greenhouse", "lever", "ashby")}


# ── per-ATS fetchers (each returns a list of plain dicts) ──────────────────────

def _greenhouse(board: str, company: str, max_age: float) -> list[dict]:
    r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", headers=_HEADERS, timeout=_TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        title = (j.get("title") or "").strip()
        age = _age_days(j.get("first_published") or j.get("updated_at"))
        if not title or age is None or age > max_age or not is_target_title(title):
            continue
        out.append({
            "company": company, "title": title, "age": age,
            "location": ((j.get("location") or {}).get("name") or "").strip(),
            "apply_url": j.get("absolute_url") or "",
            "details_url": f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{j.get('id')}",
            "text": "", "source": "greenhouse",
        })
    return out


def _lever(board: str, company: str, max_age: float) -> list[dict]:
    r = requests.get(f"https://api.lever.co/v0/postings/{board}?mode=json", headers=_HEADERS, timeout=_TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json():
        title = (j.get("text") or "").strip()
        age = _age_days(j.get("createdAt"))
        if not title or age is None or age > max_age or not is_target_title(title):
            continue
        cats = j.get("categories") or {}
        parts = [j.get("descriptionPlain") or ""]
        for block in j.get("lists") or []:
            parts.append(block.get("text") or "")
            parts.append(html_to_text(block.get("content") or ""))
        parts.append(j.get("additionalPlain") or "")
        out.append({
            "company": company, "title": title, "age": age,
            "location": (cats.get("location") or "").strip(),
            "apply_url": j.get("hostedUrl") or j.get("applyUrl") or "",
            "details_url": "", "text": "\n".join(p for p in parts if p), "source": "lever",
        })
    return out


def _ashby(board: str, company: str, max_age: float) -> list[dict]:
    r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{board}", headers=_HEADERS, timeout=_TIMEOUT)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        title = (j.get("title") or "").strip()
        age = _age_days(j.get("publishedAt"))
        if not title or age is None or age > max_age or not is_target_title(title):
            continue
        loc = (j.get("location") or "").strip()
        country = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or ""
        if country and not re.search(r"united states|^usa?$", country, re.IGNORECASE):
            continue
        if country and country not in loc:
            loc = f"{loc}, {country}" if loc else country
        if j.get("isRemote") and "remote" not in loc.lower():
            loc = f"{loc} (Remote)".strip()
        out.append({
            "company": company, "title": title, "age": age, "location": loc,
            "apply_url": j.get("jobUrl") or j.get("applyUrl") or "",
            "details_url": "",
            "text": j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or ""),
            "source": "ashby",
        })
    return out


_FETCHERS = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby}


_ISO3_SUFFIX_RE = re.compile(r",\s*([A-Z]{3})\s*$")


def _looks_us(location: str, url: str) -> bool:
    m = _ISO3_SUFFIX_RE.search(location or "")
    if m and m.group(1) != "USA":
        return False          # e.g. "Zagreb, HRV"
    return is_us_location(location, url)


def fetch_company_boards(max_age_days: int = 14, only: set[str] | None = None,
                         companies: dict[str, dict[str, str]] | None = None,
                         workers: int = 12) -> list[dict]:
    """Fetch all configured boards in parallel. Returns US, fresh, target-title listings."""
    companies = companies if companies is not None else load_companies()
    jobs = [(ats, board, name) for ats, boards in companies.items()
            if not only or ats in only for board, name in boards.items()]
    results: list[dict] = []
    failures: list[str] = []

    def run(job):
        ats, board, name = job
        return _FETCHERS[ats](board, name, float(max_age_days))

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(run, j): j for j in jobs}
        for fut in cf.as_completed(futures):
            ats, board, _ = futures[fut]
            try:
                results.extend(fut.result())
            except Exception as exc:
                failures.append(f"{ats}:{board} ({type(exc).__name__})")

    if failures:
        logger.warning("Company boards that failed to load: %s", ", ".join(sorted(failures)))
    kept = [r for r in results if r["apply_url"] and _looks_us(r["location"], r["apply_url"])]
    kept.sort(key=lambda r: r["age"])
    logger.info("Company boards: %d boards, %d fresh target roles, %d in the US",
                len(jobs) - len(failures), len(results), len(kept))
    return kept


def fetch_greenhouse_text(details_url: str, timeout: int = 20) -> str:
    try:
        r = requests.get(details_url, headers=_HEADERS, timeout=timeout)
        r.raise_for_status()
        return html_to_text(r.json().get("content") or "")
    except Exception as exc:
        logger.warning("Greenhouse detail fetch failed for %s: %s", details_url, exc)
        return ""
