"""Unique ``job_id`` for ``BasketDiscoveryJob`` (ADR-017 D3).

ADR-016 § D6 said ``BasketDiscoveryJob`` is a singleton. ADR-017 D3
supersedes that: one job per basket strategy (one per basket size),
so the ``job_id`` must be unique per ``strategy_name`` — otherwise
the ``Scheduler`` (which dedupes by ``job_id``, ADR-008) would
collapse all basket instances into one.
"""

from __future__ import annotations

from src.jobs import BasketDiscoveryJob


def test_job_id_is_namespaced_by_strategy_name():
    """``job_id`` includes the strategy name so multiple basket jobs
    do not collide in the Scheduler."""
    job_3 = BasketDiscoveryJob(strategy_name="basket_strategy_3")
    job_5 = BasketDiscoveryJob(strategy_name="basket_strategy_5")
    job_10 = BasketDiscoveryJob(strategy_name="basket_strategy_10")

    assert job_3.job_id == "basket_discovery:basket_strategy_3"
    assert job_5.job_id == "basket_discovery:basket_strategy_5"
    assert job_10.job_id == "basket_discovery:basket_strategy_10"


def test_job_ids_are_unique_across_instances():
    """No two distinct strategy names yield the same job_id."""
    names = [
        "basket_strategy_3",
        "basket_strategy_5",
        "basket_strategy_7",
        "basket_strategy_10",
    ]
    ids = [BasketDiscoveryJob(strategy_name=n).job_id for n in names]
    assert len(ids) == len(set(ids))


def test_default_strategy_name_still_produces_valid_job_id():
    """The default ``basket_strategy`` exact name is still supported
    (backward compat with single-instance configs)."""
    job = BasketDiscoveryJob()  # default strategy_name="basket_strategy"
    assert job.job_id == "basket_discovery:basket_strategy"


def test_discovery_job_boots_paused():
    """Discovery stays paused until the paired strategy arms (JobStrategy parity)."""
    job = BasketDiscoveryJob(strategy_name="basket_strategy_3")
    assert job.is_paused is True
