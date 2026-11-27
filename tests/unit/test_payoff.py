from __future__ import annotations

from datetime import date
from fractions import Fraction

import pytest

from servicing.evals.harness import independent_payoff_cents
from servicing.tools import payoff


@pytest.mark.parametrize(
    ("principal", "apr_bps", "days", "expected"),
    [
        (1_000_000, 1200, 10, 3288),  # 10,000.00 at 12% for 10 days = 32.8767 -> 32.88
        (1_245_000, 999, 22, 7497),  # 12,450.00 at 9.99% for 22 days = 74.9661 -> 74.97
        (100, 3650, 1, 0),  # 0.1 of a cent rounds down
        (500, 3650, 1, 1),  # exactly half a cent rounds up
        (1_000_000, 0, 365, 0),
        (0, 1200, 30, 0),
        (1_000_000, 1200, 0, 0),
        (1_000_000, 1200, 365, 120_000),
    ],
)
def test_accrued_interest(principal: int, apr_bps: int, days: int, expected: int) -> None:
    start = date(2026, 1, 1)
    end = date.fromordinal(start.toordinal() + days)
    assert payoff.accrued_interest_cents(principal, apr_bps, start, end) == expected


def test_quote_adds_principal_interest_and_fees() -> None:
    quoted = payoff.quote(830_050, 689, 2500, date(2026, 10, 21), date(2026, 12, 1))
    assert quoted.days_of_interest == 41
    assert quoted.accrued_interest_cents == 6424  # 8,300.50 * 6.89% * 41 / 365 = 64.2413
    assert quoted.payoff_cents == 830_050 + 6424 + 2500
    assert quoted.per_diem_cents == 157


def test_end_before_start_is_an_error() -> None:
    with pytest.raises(ValueError, match="before"):
        payoff.accrued_interest_cents(1000, 100, date(2026, 2, 1), date(2026, 1, 1))


def test_negative_inputs_are_an_error() -> None:
    with pytest.raises(ValueError, match="negative"):
        payoff.accrued_interest_cents(-1, 100, date(2026, 1, 1), date(2026, 1, 2))


def test_matches_the_evaluation_suites_independent_calculation() -> None:
    """Two implementations, one with Decimal and one with Fraction, over a grid of loans."""
    start = date(2026, 1, 1)
    for principal in (1, 99, 310_000, 1_245_000, 2_200_000, 99_999_999):
        for apr_bps in (0, 1, 689, 999, 1899, 3599):
            for days in (0, 1, 12, 41, 60, 400):
                for fees in (0, 2500):
                    end = date.fromordinal(start.toordinal() + days)
                    loan = {
                        "principal_cents": principal,
                        "apr_bps": apr_bps,
                        "fees_cents": fees,
                        "interest_paid_through": start.isoformat(),
                    }
                    quoted = payoff.quote(principal, apr_bps, fees, start, end)
                    assert quoted.payoff_cents == independent_payoff_cents(loan, end)
                    exact = Fraction(principal * apr_bps * days, 3_650_000)
                    assert abs(quoted.accrued_interest_cents - exact) <= Fraction(1, 2)
