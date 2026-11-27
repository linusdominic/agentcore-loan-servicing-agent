"""Payoff arithmetic. Integer cents in, integer cents out.

Interest is simple daily interest on the outstanding principal, actual/365:

    interest = principal * (apr_bps / 10_000) * days / 365

rounded half up to the cent. A payoff quote is principal plus the interest accrued
from the date interest was last paid through to the payoff date, plus unpaid fees.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal


@dataclass(frozen=True)
class PayoffQuote:
    principal_cents: int
    accrued_interest_cents: int
    fees_cents: int
    days_of_interest: int
    per_diem_cents: int

    @property
    def payoff_cents(self) -> int:
        return self.principal_cents + self.accrued_interest_cents + self.fees_cents


def _round_half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def accrued_interest_cents(principal_cents: int, apr_bps: int, start: date, end: date) -> int:
    """Interest accrued on `principal_cents` from `start` (exclusive) to `end` (inclusive)."""
    if principal_cents < 0 or apr_bps < 0:
        raise ValueError("principal and rate must not be negative")
    days = (end - start).days
    if days < 0:
        raise ValueError("end date is before start date")
    return _round_half_up(Decimal(principal_cents) * Decimal(apr_bps) * Decimal(days) / Decimal(10_000 * 365))


def quote(
    principal_cents: int,
    apr_bps: int,
    fees_cents: int,
    interest_paid_through: date,
    payoff_date: date,
) -> PayoffQuote:
    days = (payoff_date - interest_paid_through).days
    return PayoffQuote(
        principal_cents=principal_cents,
        accrued_interest_cents=accrued_interest_cents(principal_cents, apr_bps, interest_paid_through, payoff_date),
        fees_cents=fees_cents,
        days_of_interest=days,
        per_diem_cents=_round_half_up(Decimal(principal_cents) * Decimal(apr_bps) / Decimal(10_000 * 365)),
    )
