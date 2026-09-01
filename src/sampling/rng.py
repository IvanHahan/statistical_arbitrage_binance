"""Deterministic RNG for funnel sampling."""

from __future__ import annotations

import hashlib
import random

from src.sampling.policy import SamplePolicy
from src.utils.logging import logger


def rng_for_run(policy: SamplePolicy, context_key: str) -> random.Random:
    """Build a seeded RNG from policy seed mode and a stable context key."""
    if policy.seed == "random":
        seed = random.randrange(2**32)
    elif policy.seed == "hourly":
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        key = f"{context_key}:{now.strftime('%Y-%m-%d-%H')}"
        seed = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    else:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        key = f"{context_key}:{now.strftime('%Y-%m-%d')}"
        seed = int(hashlib.sha256(key.encode()).hexdigest()[:8], 16)
    logger.info(
        "Scored-pool sampler seed={} method={} context={}",
        seed,
        policy.method,
        context_key,
    )
    return random.Random(seed)


__all__ = ["rng_for_run"]
