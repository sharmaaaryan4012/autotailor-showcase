import re
from pathlib import Path

import pytest

from src.ai_tailor.builder import build_resume, format_report
from src.ai_tailor.inventory import load_inventory
from src.ai_tailor.jd_matcher import JDMatcher
from src.ai_tailor.patch_applier import apply_patch
from src.ai_tailor.selector import SelectionError, plan_resume
from src.manual import parse_input_text
from tests.conftest import FIXTURES, SAMPLE_BASE

# Engine tests use the sample config in tests/fixtures (see conftest.py).
TEMPLATE = SAMPLE_BASE


@pytest.fixture(scope="module")
def matcher(inv):
    return JDMatcher(inv)


# ── inventory ────────────────────────────────────────────────────────────────

def test_inventory_loads_and_every_project_is_tagged(inv):
    assert len(inv.projects) >= 6
    for p in inv.projects.values():
        assert p.skills, f"{p.id} has no skill tags"
        assert p.topics, f"{p.id} has no topic tags"


def test_resolve_aliases_and_project_names(inv):
    assert inv.resolve_skill("sklearn").name == "scikit-learn"
    assert inv.resolve_skill("postgres").name == "PostgreSQL"
    assert inv.resolve_skill("golang").name == "Go"
    assert inv.resolve_skill("Kubernetes") is None
    assert inv.resolve_project("Pocket Coach").id == "POCKETCOACH"
    assert inv.resolve_project("netprobe").id == "NETPROBE"


# ── matcher ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,absent", [
    ("We use Google Cloud and go fast", "Go"),
    ("Our R&D team", "R"),
    ("Strong JavaScript skills", "Java"),
    ("Respond swiftly to incidents", "Swift"),
    ("react to customer feedback", "React"),
])
def test_matcher_avoids_false_positives(matcher, text, absent):
    assert absent not in matcher.match(text).skills


@pytest.mark.parametrize("text,present", [
    ("Experience with C++ and Go.", "C++"),
    ("Experience with C++ and Go.", "Go"),
    ("Python or R.", "R"),
    ("Build UIs in React and Next.js", "Next.js"),
    ("JavaScript/TypeScript", "TypeScript"),
    ("Use sklearn daily", "scikit-learn"),
    ("PyTorch-based training", "PyTorch"),
])
def test_matcher_finds_real_mentions(matcher, text, present):
    assert present in matcher.match(text).skills


def test_matcher_weights_sections(matcher):
    jd = "\n".join([
        "About Us",
        "We love Terraform.",
        "Minimum Qualifications",
        "- Python and SQL",
        "Preferred Qualifications",
        "- Docker",
        "Benefits",
        "- Swift onboarding",
    ])
    m = matcher.match(jd)
    assert "Terraform" not in m.skills          # about-us text is ignored
    assert "Swift" not in m.skills              # benefits text is ignored
    assert m.skills["Python"].weight == 2.0
    assert m.skills["Docker"].weight == 1.0


def test_skill_mention_is_not_mistaken_for_heading(matcher):
    m = matcher.match("Strong skills in SQL")
    assert "SQL" in m.skills


# ── selection ────────────────────────────────────────────────────────────────

def test_no_jd_gives_the_default_resume(inv):
    from src.ai_tailor.selector import recency_key
    plan = plan_resume(inv, "")
    for rid, row in inv.rows.items():
        assert [c.name for c in plan.skills[rid]] == list(row.default)
    expected = sorted(inv.projects, key=lambda pid: recency_key(inv, pid))[:3]
    assert [c.id for c in plan.projects] == expected
    assert all(inv.projects[c.id].is_live for c in plan.projects)


def test_near_tie_prefers_live_then_newer(inv):
    from src.ai_tailor.selector import _rank
    scores = {pid: (0.0, []) for pid in inv.projects}
    scores["NETPROBE"] = (10.0, [])       # GitHub link
    scores["TRAILMAP"] = (9.5, [])        # live site, within 10%
    scores["CHURNCAST"] = (5.0, [])
    ranked = _rank(inv, scores)
    assert ranked[:3] == ["TRAILMAP", "NETPROBE", "CHURNCAST"]
    scores["TRAILMAP"] = (8.0, [])        # clear gap: score wins
    assert _rank(inv, scores)[:2] == ["NETPROBE", "TRAILMAP"]


def test_order_recent_keeps_picks_and_bullets(inv):
    pins = ["TRAILMAP", "NETPROBE", "POCKETCOACH"]
    rel = plan_resume(inv, "", project_pins=pins)
    rec = plan_resume(inv, "", project_pins=pins, order="recent")
    assert {(c.id, c.bullets) for c in rel.projects} == {(c.id, c.bullets) for c in rec.projects}
    assert [c.id for c in rec.projects] == ["POCKETCOACH", "TRAILMAP", "NETPROBE"]
    with pytest.raises(SelectionError, match="Order"):
        plan_resume(inv, "", order="alphabetical")


def test_selection_is_deterministic(inv):
    jd = "Requirements: Python, PyTorch, distributed systems, AWS, Docker, LLM agents"
    a = plan_resume(inv, jd)
    b = plan_resume(inv, jd)
    assert [c.id for c in a.projects] == [c.id for c in b.projects]
    assert {k: [c.name for c in v] for k, v in a.skills.items()} == \
           {k: [c.name for c in v] for k, v in b.skills.items()}


def test_jd_steers_project_choice(inv):
    vision = plan_resume(inv, "Requirements:\n- PyTorch, NumPy, computer vision, deep learning")
    assert vision.projects[0].id == "SIGHTLINE"
    network = plan_resume(inv, "Requirements:\n- Linux networking, TCP/IP, packet analysis")
    assert network.projects[0].id == "NETPROBE"
    ios = plan_resume(inv, "Requirements:\n- Swift, SwiftUI, iOS")
    assert ios.projects[0].id == "POCKETCOACH"
    ds = plan_resume(inv, "Requirements:\n- scikit-learn, XGBoost, A/B testing, R, statistics")
    assert ds.projects[0].id == "CHURNCAST"


def test_pinned_projects_and_layouts(inv):
    two = plan_resume(inv, "", project_pins=["pocketcoach", "ChurnCast"])
    assert [(c.id, c.bullets) for c in two.projects] == [("POCKETCOACH", 4), ("CHURNCAST", 4)]
    one = plan_resume(inv, "Requirements: Swift", project_pins=["NetProbe"])
    assert one.projects[0].id == "NETPROBE"
    assert len(one.projects) in (2, 3)
    forced = plan_resume(inv, "", project_pins=["pocketcoach"], project_count=2)
    assert [c.bullets for c in forced.projects] == [4, 4]


def test_unknown_or_too_many_pins_fail(inv):
    with pytest.raises(SelectionError, match="Unknown project"):
        plan_resume(inv, "", project_pins=["NotAProject"])
    with pytest.raises(SelectionError, match="At most 3"):
        plan_resume(inv, "", project_pins=["POCKETCOACH", "SIGHTLINE", "TRAILMAP", "NETPROBE"])
    with pytest.raises(SelectionError, match="not in config/skills.yaml"):
        plan_resume(inv, "", skill_pins=["Kubernetes"])


def test_pinned_skills_go_first_on_their_row(inv):
    plan = plan_resume(inv, "", skill_pins=["Swift", "NumPy"])
    assert plan.skills["SKILLS_LANG"][0].name == "Swift"
    assert plan.skills["SKILLS_AI_ML"][0].name == "NumPy"


def test_skill_rows_never_exceed_budget(inv):
    everything = ", ".join(inv.skills)
    plan = plan_resume(inv, f"Requirements: {everything}")
    for rid, row in inv.rows.items():
        assert len(", ".join(c.name for c in plan.skills[rid])) <= row.max_chars


def test_jd_skills_outside_inventory_never_appear(inv):
    plan = plan_resume(inv, "Requirements: Kubernetes, Spark, Rust, Scala, Snowflake")
    names = {c.name for row in plan.skills.values() for c in row}
    assert names <= set(inv.skills)
    assert not names & {"Kubernetes", "Spark", "Rust", "Scala", "Snowflake"}


def test_track_selection(inv):
    assert plan_resume(inv, "", title="Data Scientist").track == "DATA_SCIENCE"
    assert plan_resume(inv, "", title="ML Engineer").track == "AI_ENGINEERING"
    assert plan_resume(inv, "", track="ds").track == "DATA_SCIENCE"


# ── builder ──────────────────────────────────────────────────────────────────

def test_build_fills_slots_and_passes_audit(inv):
    base = TEMPLATE.read_text(encoding="utf-8")
    plan = plan_resume(inv, "Requirements: Swift, SwiftUI, Pydantic", title="iOS Engineer")
    html = build_resume(base, plan, inv)
    assert "SwiftUI" in html
    projects = html.split("<!-- ID: PROJECTS_START -->", 1)[1]
    assert projects.count("<li>") == 9
    assert inv.projects["POCKETCOACH"].header in projects
    report = format_report(plan, inv, "Acme", "iOS Engineer")
    assert "POCKETCOACH" in report and "pinned" not in report.split("Projects:")[1].split("Skills:")[0]


def test_patch_applier_drops_unknown_llm_keywords(tmp_path, sample_everywhere):
    base = tmp_path / "base.md"
    base.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
    html = apply_patch(str(base), ["Kubernetes", "pytorch", "Swift"], ["POCKETCOACH", "BOGUS"], "AI_ENGINEERING")
    skills = re.search(r"<h2>Skills</h2>(.*?)<h2>", html, re.S).group(1)
    assert "Kubernetes" not in skills
    assert "Swift" in skills
    assert "pocketcoach.johndoe.dev" in html


# ── manual input parsing ─────────────────────────────────────────────────────

def test_parse_manual_headers():
    text = "\n".join([
        "Company: Acme",
        "Role: ML Engineer",
        "Projects: NETPROBE, Pocket Coach",
        "Skills: Swift; Go",
        "Project Count: 2",
        "Track: ai",
        "---",
        "We need PyTorch.",
    ])
    d = parse_input_text(text)
    assert d["company"] == "Acme" and d["title"] == "ML Engineer"
    assert d["projects"] == ["NETPROBE", "Pocket Coach"]
    assert d["skills"] == ["Swift", "Go"]
    assert d["project_count"] == 2
    assert d["jd_text"] == "We need PyTorch."


def test_parse_raw_jd_reads_inline_company():
    d = parse_input_text("Some intro\n**Company:** SpotHero\nWe need Python.")
    assert d["company"] == "SpotHero"
    assert "We need Python." in d["jd_text"]


def test_keywords_header_still_works():
    d = parse_input_text("Keywords: PyTorch, CUDA\n---\nJD")
    assert d["skills"] == ["PyTorch", "CUDA"]


# ── bullet selection, experience order, gaps, excludes ───────────────────────

def test_no_jd_keeps_hand_picked_bullets(inv):
    plan = plan_resume(inv, "")
    for c in plan.projects:
        p = inv.projects[c.id]
        assert [p.bullets[4][i] for i in c.bullet_indices] == list(p.bullets[c.bullets])


def test_jd_picks_relevant_bullets_and_keeps_the_lead(inv):
    plan = plan_resume(inv, "Requirements:\n- PostgreSQL, payments ledger, state machines",
                       project_pins=["SIGHTLINE", "LEDGERFLOW", "TRAILMAP"])
    ledger = plan.projects[1]
    assert ledger.bullets == 3
    assert ledger.bullet_indices[0] == 0          # summary bullet always first
    assert 3 in ledger.bullet_indices             # the Postgres state-machine bullet is chosen


def test_experience_is_reordered_not_changed(inv):
    base = TEMPLATE.read_text(encoding="utf-8")
    plan = plan_resume(inv, "Requirements:\n- React frontend and data visualization dashboards")
    html = build_resume(base, plan, inv)
    globex = re.search(r"Globex Corporation.*?</ul>", html, re.S).group(0)
    ids = re.findall(r"ID: (GLOBEX_\d+)", globex)
    assert ids[0] == "GLOBEX_01" and ids[1] == "GLOBEX_04"
    assert sorted(ids) == ["GLOBEX_01", "GLOBEX_02", "GLOBEX_03", "GLOBEX_04"]


def test_gap_report_lists_unclaimed_tools(inv):
    plan = plan_resume(inv, "Requirements:\n- Kubernetes, Spark and Python")
    assert {"Kubernetes", "Spark"} <= set(plan.match.gaps)
    assert "Python" not in plan.match.gaps
    report = format_report(plan, inv)
    assert "Kubernetes" in report.split("Gaps")[1]


def test_excludes(inv):
    plan = plan_resume(inv, "Requirements: Swift, SwiftUI, iOS", exclude_projects=["POCKETCOACH"],
                       exclude_skills=["Python", "Docker"])
    assert "POCKETCOACH" not in [c.id for c in plan.projects]
    names = {c.name for row in plan.skills.values() for c in row}
    assert not names & {"Python", "Docker"}
    with pytest.raises(SelectionError, match="pinned and excluded"):
        plan_resume(inv, "", project_pins=["SIGHTLINE"], exclude_projects=["sightline"])


def test_parse_exclude_headers():
    d = parse_input_text("Exclude Projects: PacketLens\nExclude Skills: R, Java\n---\nJD")
    assert d["exclude_projects"] == ["PacketLens"]
    assert d["exclude_skills"] == ["R", "Java"]


def test_inventory_rejects_bad_bullet_tags(tmp_path):
    from src.ai_tailor.inventory import InventoryError
    text = (FIXTURES / "projects.yaml").read_text(encoding="utf-8")
    bad = text.replace("- [Swift, SwiftUI, FastAPI, mobile]", "- [Kubernetes, mobile]", 1)
    assert bad != text
    path = tmp_path / "projects.yaml"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(InventoryError, match="Kubernetes"):
        load_inventory(FIXTURES / "skills.yaml", path, FIXTURES / "experience.yaml")


# ── rendered PDF (needs Playwright's Chromium) ───────────────────────────────

def test_render_and_ats_read_back(inv, tmp_path):
    pytest.importorskip("playwright")
    from src.manual import run_ats_check
    from src.renderer.pdf_generator import render_to_pdf

    plan = plan_resume(inv, "Requirements: Swift, SwiftUI, NumPy")
    html = build_resume(TEMPLATE.read_text(encoding="utf-8"), plan, inv)
    pdf = tmp_path / "r.pdf"
    if not render_to_pdf(html, str(pdf)):
        pytest.skip("Chromium not available")
    assert run_ats_check(pdf, html, plan, inv) == []

    from src.renderer.ats_check import check_pdf
    problems = check_pdf(pdf, ["Kubernetes"], ["https://example.com"])
    assert len(problems) == 2


def test_every_sample_bullet_renders_on_one_line(inv):
    """The 12-line project budget assumes every header and bullet is exactly one line."""
    pytest.importorskip("playwright")
    from src.ai_tailor.doctor import wrapped_lines
    try:
        wrapped = wrapped_lines(inv)
    except Exception as exc:
        pytest.skip(f"Chromium not available: {exc}")
    assert wrapped == []


def test_every_sample_project_fits_one_page_in_every_slot(inv):
    pytest.importorskip("playwright")
    from src.ai_tailor.doctor import overflowing_layouts
    assert overflowing_layouts(inv, TEMPLATE.read_text(encoding="utf-8")) == []
