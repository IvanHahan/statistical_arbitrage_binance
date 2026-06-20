"""Static-guard test enforcing the no-runtime-mode-switch invariant.

T-034c (ADR-011) deletes ``Runner.switch_mode``, the ``Mode`` enum,
``RunnerBusy``, and the ``_mode_lock`` on ``Runner``. The
two-image-per-mode deployment model means the active mode (testnet
vs live) is selected at image build time via ``Settings.mode`` and
the ``MODE`` env var; there is no runtime switch on the runner.

The two Telegram bots (one per image, see ADR-011 § D4) reflect
this: the bot can only see its own image's mode, so a ``/mode`` or
"Switch to …" button is meaningless in the two-image world.

The test enforces the invariant at the source level so any future
change that re-introduces runtime mode switching is caught by CI
before it lands. See ``docs/adrs/adr-011-one-image-per-mode.md`` §
D5 + the AGENTS.md anti-patterns block ("Bypassing the two-image
model by re-introducing ``Runner.switch_mode`` …").
"""

from pathlib import Path

import pytest


SRC_DIR = Path(__file__).resolve().parents[2] / "src"
RUNNER_PY = SRC_DIR / "runner.py"

# Tokens that must not appear in src/runner.py after T-034c. Listed
# in a tuple so the parametrize below iterates each token as a
# separate test case (cleaner failure messages).
_FORBIDDEN_TOKENS = (
    "switch_mode",  # Runner.switch_mode method (and any reference)
    "Mode.TESTNET",  # Mode enum member references
    "Mode.LIVE",  # Mode enum member references
    "RunnerBusy",  # Exception class + references
    "_mode_lock",  # Async lock attribute
)


@pytest.mark.parametrize("token", _FORBIDDEN_TOKENS)
def test_runner_does_not_contain_forbidden_token(token):
    """``src/runner.py`` must not contain any of the forbidden
    runtime-mode-switch tokens.

    If this test fails, the runtime mode switch has been re-introduced
    on ``Runner``. Per ADR-011 the two-image model is binding; a
    re-introduction of the runtime switch requires a new ADR that
    supersedes ADR-011 § D5.
    """
    assert RUNNER_PY.is_file(), f"{RUNNER_PY} should exist"
    text = RUNNER_PY.read_text()
    assert token not in text, (
        f"src/runner.py must not contain {token!r} (T-034c binding "
        f"invariant per ADR-011 § D5 + AGENTS.md anti-patterns). "
        f"Re-introducing the runtime mode switch requires a new ADR "
        f"that supersedes ADR-011."
    )


def test_runner_does_not_define_mode_enum():
    """T-034c deletes the ``Mode`` enum entirely. No class definition
    named ``Mode`` (or ``class Mode(Enum)``) may exist in
    ``src/runner.py``. The mode is a string on ``Settings``
    (``Settings.mode``) — no enum.
    """
    text = RUNNER_PY.read_text()
    assert "class Mode" not in text, (
        "src/runner.py must not define a Mode class (T-034c; ADR-011 § D5). "
        "The mode is a string on Settings (Settings.mode)."
    )


def test_runner_does_not_import_enum():
    """The ``Mode`` enum was the only consumer of ``Enum`` in
    ``src/runner.py``. After T-034c the import must be gone.
    """
    text = RUNNER_PY.read_text()
    assert "from enum import" not in text, (
        "src/runner.py must not import from enum (T-034c; the Mode enum "
        "and its Enum import are both gone)."
    )
