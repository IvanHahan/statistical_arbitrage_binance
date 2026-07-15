"""Static-guard: no runtime mode switch anywhere under ``src/``.

ADR-011 / ADR-012: mode is startup-only via ``MODE`` env. The old
``Runner.switch_mode`` path is gone with ``src/runner.py``; this guard
keeps the forbidden tokens from reappearing under ``src/``.
"""

from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[2] / "src"

_FORBIDDEN_TOKENS = (
    "switch_mode",
    "Mode.TESTNET",
    "Mode.LIVE",
    "RunnerBusy",
    "_mode_lock",
)


def _iter_src_py_files():
    return sorted(SRC_DIR.rglob("*.py"))


@pytest.mark.parametrize("token", _FORBIDDEN_TOKENS)
def test_src_does_not_contain_forbidden_mode_switch_token(token):
    hits = []
    for path in _iter_src_py_files():
        text = path.read_text()
        if token in text:
            hits.append(str(path.relative_to(SRC_DIR.parent)))
    assert not hits, (
        f"{token!r} must not appear under src/ (ADR-011/012). Found in: {hits}"
    )


def test_runner_module_is_gone():
    assert not (SRC_DIR / "runner.py").exists(), (
        "src/runner.py was removed; re-introducing Runner requires a new ADR"
    )
