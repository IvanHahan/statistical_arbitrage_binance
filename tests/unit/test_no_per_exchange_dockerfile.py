"""Static-guard: no per-exchange Dockerfiles (ADR-019 Phase 3)."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.unit
def test_no_per_exchange_dockerfile_variants():
    allowed = {"Dockerfile.prod"}
    forbidden = [
        p for p in ROOT.glob("Dockerfile.*") if p.name not in allowed
    ]
    assert not forbidden, (
        "Per-exchange Dockerfiles are forbidden under ADR-019/012. "
        f"Found: {[p.name for p in forbidden]}"
    )
