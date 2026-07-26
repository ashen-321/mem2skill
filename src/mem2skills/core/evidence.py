"""Evidence primitives for the continual-learning loop.

`skills.score` is the synthesis prior: it is copied from the source pattern and
never revised. Evidence — did recall surface this skill, was it then applied, and
did that application succeed — lives in `recall_impressions` and is folded into
the `skills.use_count / success_count / fail_count / last_used` aggregates by
`core.learner`.

This module holds the one statistic those aggregates are read through, so
promotion and retirement cannot disagree about what "enough evidence" means.
"""

import math
import sqlite3

EVIDENCE_COLUMNS = ("use_count", "last_used", "success_count", "fail_count")


def wilson_lower_bound(successes: int, failures: int, z: float = 1.96) -> float:
    """Lower bound of the Wilson score interval for a success rate.

    Used instead of the raw rate, or of a Laplace-smoothed one, because both
    reward tiny samples: a single success gives a raw rate of 1.0 and a Laplace
    estimate of 0.67, either of which would promote a skill on one observation.
    The Wilson bound stays near zero until the sample supports the estimate.

    Args:
        successes: Applications with a successful outcome
        failures: Applications with a failed outcome
        z: Standard-normal quantile (1.96 = 95% one-sided confidence)

    Returns:
        Lower confidence bound in [0.0, 1.0]; 0.0 when there are no observations
    """
    n = successes + failures
    if n <= 0:
        return 0.0

    phat = successes / n
    denominator = 1 + z**2 / n
    centre = phat + z**2 / (2 * n)
    margin = z * math.sqrt((phat * (1 - phat) + z**2 / (4 * n)) / n)
    return max(0.0, (centre - margin) / denominator)


def has_evidence_columns(conn: sqlite3.Connection) -> bool:
    """Whether this database carries the schema v6 evidence aggregates.

    Enabling recall never runs DDL, so a v5 database can be queried by the
    prompt path without ever being migrated. Every evidence reader checks this
    first and degrades to the synthesis prior instead of raising.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(skills)").fetchall()}
    return set(EVIDENCE_COLUMNS).issubset(columns)
