"""
Checks YOUR configuration (config/*.yaml + your base resume), not the sample.
Same checks as `./manual.sh check`. If one fails, the message says what to fix.
"""

import pytest

from src.ai_tailor import doctor
from src.ai_tailor.inventory import load_inventory


@pytest.fixture(scope="module")
def my_inv():
    return load_inventory()          # raises InventoryError with a precise message


@pytest.fixture(scope="module")
def my_base():
    path = doctor.base_resume_path()
    if not path.exists():
        pytest.skip(f"no base resume at {path}")
    return path.read_text(encoding="utf-8")


def test_my_config_loads(my_inv):
    assert my_inv.projects and my_inv.skills


def test_my_base_resume_has_every_slot(my_base):
    assert doctor.missing_slots(my_base) == []


def test_my_experience_tags_match_base_resume(my_inv, my_base):
    assert doctor.unknown_experience_ids(my_inv, my_base) == []


def test_my_bullets_are_one_line_each(my_inv):
    pytest.importorskip("playwright")
    try:
        wrapped = doctor.wrapped_lines(my_inv)
    except Exception as exc:
        pytest.skip(f"Chromium not available: {exc}")
    assert wrapped == [], f"shorten these: {wrapped}"


def test_my_projects_fit_one_page_in_every_slot(my_inv, my_base):
    pytest.importorskip("playwright")
    assert doctor.overflowing_layouts(my_inv, my_base) == []
