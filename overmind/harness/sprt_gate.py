"""Fishtest-style Sequential Probability Ratio Test (SPRT) for SC2 A/B gating.

Stops evaluation early as soon as the log-likelihood ratio (LLR) crosses the
upper (H1: candidate >= +elo1) or lower (H0: candidate <= elo0) bound, avoiding
both noisy fixed-3-game ships and wasted compute on obvious wins/losses.

Supports trinomial (W, D, L) scoring with logistic Elo model.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class SPRTResult:
    decision: str  # "ACCEPT_H1", "REJECT_H0", or "CONTINUE"
    llr: float
    lower_bound: float
    upper_bound: float
    wins: int
    draws: int
    losses: int

    @property
    def games(self) -> int:
        return self.wins + self.draws + self.losses


def elo_to_score(elo: float) -> float:
    return 1.0 / (1.0 + 10.0 ** (-elo / 400.0))


def sprt_evaluate(
    wins: int,
    draws: int,
    losses: int,
    elo0: float = 0.0,
    elo1: float = 35.0,
    alpha: float = 0.05,
    beta: float = 0.05,
) -> SPRTResult:
    """Compute trinomial Wald SPRT log-likelihood ratio and accept/reject status."""
    lower = math.log(beta / (1.0 - alpha))
    upper = math.log((1.0 - beta) / alpha)
    n = wins + draws + losses
    if n == 0:
        return SPRTResult("CONTINUE", 0.0, lower, upper, wins, draws, losses)

    # Regularized empirical score & variance (trinomial W/D/L)
    s_hat = (wins + 0.5 * draws) / n
    var = (
        wins * (1.0 - s_hat) ** 2
        + draws * (0.5 - s_hat) ** 2
        + losses * (0.0 - s_hat) ** 2
    ) / n
    # Floor variance for tiny N so early all-win/all-loss streaks stay well-behaved
    var = max(var, 0.05)

    s0 = elo_to_score(elo0)
    s1 = elo_to_score(elo1)
    # Normal-approximation trinomial LLR (matches Fishtest's standard LLR formula)
    llr = 0.5 * n * math.log(
        ((s_hat - s0) ** 2 + var) / max(1e-12, (s_hat - s1) ** 2 + var)
    )

    if llr >= upper:
        decision = "ACCEPT_H1"
    elif llr <= lower:
        decision = "REJECT_H0"
    else:
        decision = "CONTINUE"

    return SPRTResult(decision, llr, lower, upper, wins, draws, losses)
