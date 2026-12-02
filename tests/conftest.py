"""
Shared fixtures. Engine tests run against the SAMPLE config in tests/fixtures/
(fictional candidate John Doe), so they pass no matter what your own config holds.
tests/test_config.py separately checks YOUR config in config/.
"""

from pathlib import Path

import pytest

from src.ai_tailor.inventory import load_inventory

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE_BASE = FIXTURES / "base_resume.md"


def load_sample():
    return load_inventory(FIXTURES / "skills.yaml", FIXTURES / "projects.yaml", FIXTURES / "experience.yaml")


@pytest.fixture(scope="session")
def inv():
    return load_sample()


@pytest.fixture
def sample_everywhere(monkeypatch, inv):
    """Make code that calls default_inventory() use the sample config too."""
    import src.ai_tailor.inventory as inventory_mod
    import src.ai_tailor.patch_applier as patch_mod
    import src.filtering.fit as fit_mod
    import src.manual as manual_mod

    for mod in (inventory_mod, patch_mod, fit_mod, manual_mod):
        if hasattr(mod, "default_inventory"):
            monkeypatch.setattr(mod, "default_inventory", lambda: inv)
    return inv
