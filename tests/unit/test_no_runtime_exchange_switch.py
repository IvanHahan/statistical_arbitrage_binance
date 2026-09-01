"""Static-guard: no runtime exchange switch anywhere under ``src/``.

ADR-019: ``EXCHANGE`` is startup-only via env, sibling of ``MODE``.
"""

from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[2] / "src"

_FORBIDDEN_TOKENS = (
    "switch_exchange",
    "set_exchange(",
)

# ``Settings.exchange`` is the pydantic field; forbid runtime reassignment.
_FORBIDDEN_ASSIGNMENT = "self.exchange ="

_ALLOWED_ASSIGNMENT_FILES = frozenset(
    {
        # No files currently assign self.exchange; keep hook for Settings if needed.
    }
)


def _iter_src_py_files():
    return sorted(SRC_DIR.rglob("*.py"))


@pytest.mark.parametrize("token", _FORBIDDEN_TOKENS)
def test_src_does_not_contain_forbidden_exchange_switch_token(token):
    hits = []
    for path in _iter_src_py_files():
        text = path.read_text()
        if token in text:
            hits.append(str(path.relative_to(SRC_DIR.parent)))
    assert not hits, (
        f"{token!r} must not appear under src/ (ADR-019). Found in: {hits}"
    )


def test_src_does_not_assign_exchange_outside_settings():
    hits = []
    for path in _iter_src_py_files():
        rel = path.relative_to(SRC_DIR)
        if rel.as_posix() in _ALLOWED_ASSIGNMENT_FILES:
            continue
        if _FORBIDDEN_ASSIGNMENT in path.read_text():
            hits.append(str(rel))
    assert not hits, (
        f"{_FORBIDDEN_ASSIGNMENT!r} outside allowed files (ADR-019). "
        f"Found in: {hits}"
    )
