from datetime import datetime, timedelta, timezone

import pytest

from src.filtering.fit import score_job, title_score
from src.scraper import ats_boards
from src.scraper.ats_boards import _looks_us, html_to_text, is_target_title
from src.scraper.state_manager import StateManager


# ── titles ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("title", [
    "Software Engineer, New Grad",
    "Machine Learning Engineer",
    "Applied AI Engineer",
    "Data Scientist, Integrity",
    "Member of Technical Staff (Software Engineer, Agent Engine)",
    "Software Engineer I, Backend",
])
def test_target_titles_kept(title):
    assert is_target_title(title)


@pytest.mark.parametrize("title", [
    "Senior Machine Learning Engineer",
    "Staff Software Engineer",
    "Machine Learning Engineer Intern",
    "Research Scientist, Alignment",
    "Technical Sourcer - Data Science/Machine Learning",
    "Account Executive, AI",
    "Contract Student Worker - Data Scientist",
    "Product Designer",
])
def test_non_target_titles_dropped(title):
    assert not is_target_title(title)


def test_title_score_prefers_entry_level_ml():
    assert title_score("Machine Learning Engineer, New Grad") == 1.0
    assert title_score("Machine Learning Engineer") > title_score("Software Engineer")
    assert title_score("Software Engineer, University Graduate") > title_score("Software Engineer")
    assert title_score("Product Manager") < 0.2


# ── locations ────────────────────────────────────────────────────────────────

def test_location_filter():
    assert not _looks_us("Zagreb, HRV", "")
    assert _looks_us("San Francisco, CA", "")
    assert _looks_us("Austin, TX, USA", "")


# ── fit ──────────────────────────────────────────────────────────────────────

GOOD_JD = """Machine Learning Engineer, New Grad
Minimum Qualifications
- Python, PyTorch, SQL, Docker
- Experience building LLM agents and data pipelines
- FastAPI or REST APIs
"""

BAD_JD = """Software Engineer
Minimum Qualifications
- Strong Scala, Kotlin and Ruby
- Kubernetes, Kafka, Spark, Snowflake
- 2+ years of experience
"""


def test_fit_rewards_overlap_and_punishes_gaps(inv):
    good = score_job("Machine Learning Engineer, New Grad", GOOD_JD, inv)
    bad = score_job("Software Engineer", BAD_JD, inv)
    assert good.score >= 70
    assert bad.score < 40
    assert {"Kubernetes", "Spark"} <= set(bad.gaps)
    assert any("2+ years" in p for p in bad.penalties)
    assert "PyTorch" in good.matched_skills


def test_fit_is_deterministic(inv):
    a = score_job("ML Engineer", GOOD_JD, inv)
    b = score_job("ML Engineer", GOOD_JD, inv)
    assert a.score == b.score and a.parts == b.parts


# ── daily cap ────────────────────────────────────────────────────────────────

def test_daily_delivery_count(tmp_path):
    state = StateManager(tmp_path / "state.json")
    assert state.delivered_today() == 0
    state.record_delivery("https://x/1", "SWE", "Acme", 80)
    state.record_delivery("https://x/2", "MLE", "Acme", 75)
    state.save()
    again = StateManager(tmp_path / "state.json")
    assert again.delivered_today() == 2


# ── board parsing (no network) ───────────────────────────────────────────────

class _Resp:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


def test_ashby_parsing_filters_age_title_and_country(monkeypatch):
    data = {"jobs": [
        {"title": "Software Engineer, New Grad", "publishedAt": _iso(1), "location": "San Francisco",
         "address": {"postalAddress": {"addressCountry": "United States"}}, "jobUrl": "https://a/1",
         "descriptionPlain": "Python and FastAPI"},
        {"title": "Senior Software Engineer", "publishedAt": _iso(1), "location": "SF", "jobUrl": "https://a/2"},
        {"title": "ML Engineer", "publishedAt": _iso(40), "location": "SF", "jobUrl": "https://a/3"},
        {"title": "ML Engineer", "publishedAt": _iso(1), "location": "Doha",
         "address": {"postalAddress": {"addressCountry": "Qatar"}}, "jobUrl": "https://a/4"},
    ]}
    monkeypatch.setattr(ats_boards.requests, "get", lambda *a, **k: _Resp(data))
    rows = ats_boards._ashby("acme", "Acme", 14)
    assert [r["apply_url"] for r in rows] == ["https://a/1"]
    assert rows[0]["text"] == "Python and FastAPI"


def test_greenhouse_parsing_defers_content(monkeypatch):
    data = {"jobs": [
        {"id": 7, "title": "Machine Learning Engineer", "first_published": _iso(2),
         "location": {"name": "New York, NY"}, "absolute_url": "https://g/7"},
        {"id": 8, "title": "Recruiter", "first_published": _iso(2), "location": {"name": "NY"},
         "absolute_url": "https://g/8"},
    ]}
    monkeypatch.setattr(ats_boards.requests, "get", lambda *a, **k: _Resp(data))
    rows = ats_boards._greenhouse("acme", "Acme", 14)
    assert len(rows) == 1
    assert rows[0]["details_url"].endswith("/boards/acme/jobs/7")
    assert rows[0]["text"] == ""


def test_html_to_text():
    assert html_to_text("&lt;p&gt;Use &lt;b&gt;Python&lt;/b&gt;&lt;/p&gt;&lt;ul&gt;&lt;li&gt;SQL&lt;/li&gt;&lt;/ul&gt;") \
        .replace("\n", " ").split() == ["Use", "Python", "-", "SQL"]
