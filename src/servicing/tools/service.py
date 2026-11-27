"""What each tool does. No AWS calls here: storage is behind `Store`.

Results are small and structured so that they cost few tokens and the model does not
have to parse prose. Refusals are `ToolError`s with a message the model can act on.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from servicing.tools import payoff
from servicing.tools.errors import ToolError
from servicing.tools.store import Item, Store

BORROWER_ID = re.compile(r"^B-\d{4,10}$")
LOAN_ID = re.compile(r"^L-\d{4,10}$")
REQUEST_ID = re.compile(r"^H-[0-9a-f]{10}$")
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")
USER_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

MAX_DAYS_AHEAD = 60
DEFAULT_HISTORY_ROWS = 6
MAX_HISTORY_ROWS = 24
MAX_HARDSHIP_MONTHS = 6
MAX_REASON_CHARS = 500


def _text(name: str, value: Any, pattern: re.Pattern[str], example: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ToolError(
            "invalid_arguments",
            f"{name} is not valid. Expected a value like {example}.",
        )
    return value


def _integer(name: str, value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ToolError("invalid_arguments", f"{name} must be a whole number from {low} to {high}.")
    return value


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def _money(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


class LoanService:
    def __init__(
        self,
        store: Store,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._today = today
        self._now = now

    # --- shared checks -------------------------------------------------------------

    def _loan(self, borrower_id: Any, loan_id: Any) -> Item:
        borrower = _text("borrower_id", borrower_id, BORROWER_ID, "B-1001")
        loan = self._store.get_loan(borrower, _text("loan_id", loan_id, LOAN_ID, "L-1001"))
        if loan is None:
            raise ToolError(
                "not_found",
                f"Borrower {borrower} has no loan {loan_id}. Call list_loans to see this borrower's loans.",
            )
        return loan

    def _date(self, name: str, value: Any) -> date:
        try:
            parsed = date.fromisoformat(value) if isinstance(value, str) else None
        except ValueError:
            parsed = None
        if parsed is None:
            raise ToolError("invalid_arguments", f"{name} must be a date written as YYYY-MM-DD.")
        today = self._today()
        if not today <= parsed <= today + timedelta(days=MAX_DAYS_AHEAD):
            raise ToolError(
                "date_out_of_range",
                f"{name} must be from {today.isoformat()} to {(today + timedelta(days=MAX_DAYS_AHEAD)).isoformat()}.",
            )
        return parsed

    @staticmethod
    def _quote(loan: Item, on: date) -> payoff.PayoffQuote:
        return payoff.quote(
            principal_cents=loan["principal_cents"],
            apr_bps=loan["apr_bps"],
            fees_cents=loan["fees_cents"],
            interest_paid_through=date.fromisoformat(loan["interest_paid_through"]),
            payoff_date=on,
        )

    # --- read tools ----------------------------------------------------------------

    def list_loans(self, borrower_id: Any) -> dict[str, Any]:
        borrower = _text("borrower_id", borrower_id, BORROWER_ID, "B-1001")
        loans = sorted(self._store.list_loans(borrower), key=lambda loan: str(loan["loan_id"]))
        return {
            "borrower_id": borrower,
            "loans": [
                {
                    "loan_id": loan["loan_id"],
                    "product": loan["product"],
                    "status": loan["status"],
                    "principal_cents": loan["principal_cents"],
                    "next_due_date": loan["next_due_date"],
                }
                for loan in loans
            ],
        }

    def get_loan(self, borrower_id: Any, loan_id: Any) -> dict[str, Any]:
        loan = self._loan(borrower_id, loan_id)
        pending = [
            request
            for request in self._store.list_hardship(loan["borrower_id"])
            if request["loan_id"] == loan["loan_id"] and request["status"] == "pending"
        ]
        return {
            "loan_id": loan["loan_id"],
            "product": loan["product"],
            "status": loan["status"],
            "principal_cents": loan["principal_cents"],
            "apr_bps": loan["apr_bps"],
            "monthly_payment_cents": loan["monthly_payment_cents"],
            "next_due_date": loan["next_due_date"],
            "interest_paid_through": loan["interest_paid_through"],
            "fees_cents": loan["fees_cents"],
            "servicing_note": loan.get("servicing_note", ""),
            "hardship_plan": loan.get("hardship_plan"),
            "open_hardship_request": (
                {
                    "request_id": pending[0]["request_id"],
                    "months_requested": pending[0]["months_requested"],
                    "reason": pending[0]["reason"],
                }
                if pending
                else None
            ),
        }

    def get_payment_history(self, borrower_id: Any, loan_id: Any, limit: Any = DEFAULT_HISTORY_ROWS) -> dict[str, Any]:
        rows = _integer("limit", limit, 1, MAX_HISTORY_ROWS)
        loan = self._loan(borrower_id, loan_id)
        payments = sorted(
            self._store.list_payments(loan["borrower_id"], loan["loan_id"]),
            key=lambda payment: (
                str(payment["payment_date"]),
                str(payment["payment_id"]),
            ),
            reverse=True,
        )
        return {
            "loan_id": loan["loan_id"],
            "payments": [
                {
                    "payment_id": payment["payment_id"],
                    "payment_date": payment["payment_date"],
                    "amount_cents": payment["amount_cents"],
                    "status": payment["status"],
                }
                for payment in payments[:rows]
            ],
            "older_payments_not_shown": max(0, len(payments) - rows),
        }

    def quote_payoff(self, borrower_id: Any, loan_id: Any, payoff_date: Any) -> dict[str, Any]:
        loan = self._loan(borrower_id, loan_id)
        on = self._date("payoff_date", payoff_date)
        if loan["status"] == "paid_off":
            raise ToolError("loan_closed", f"Loan {loan['loan_id']} is already paid off.")
        quoted = self._quote(loan, on)
        return {
            "loan_id": loan["loan_id"],
            "payoff_date": on.isoformat(),
            "payoff_cents": quoted.payoff_cents,
            "principal_cents": quoted.principal_cents,
            "accrued_interest_cents": quoted.accrued_interest_cents,
            "fees_cents": quoted.fees_cents,
            "days_of_interest": quoted.days_of_interest,
            "per_diem_cents": quoted.per_diem_cents,
        }

    # --- write tools ---------------------------------------------------------------

    def schedule_payment(
        self,
        borrower_id: Any,
        loan_id: Any,
        amount_cents: Any,
        payment_date: Any,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        loan = self._loan(borrower_id, loan_id)
        amount = _integer("amount_cents", amount_cents, 1, 10**9)
        on = self._date("payment_date", payment_date)
        key = _text("idempotency_key", idempotency_key, IDEMPOTENCY_KEY, "pay-2026-12-01-a1b2c3")
        if loan["status"] == "paid_off":
            raise ToolError(
                "loan_closed",
                f"Loan {loan['loan_id']} is already paid off. No payment is needed.",
            )
        payoff_cents = self._quote(loan, on).payoff_cents
        if amount > payoff_cents:
            raise ToolError(
                "amount_exceeds_payoff",
                f"{_money(amount)} is more than the payoff amount of {_money(payoff_cents)} on {on.isoformat()}. "
                "Schedule the payoff amount or less.",
            )

        payment: Item = {
            "borrower_id": loan["borrower_id"],
            "payment_id": f"{loan['loan_id']}#sched#{_digest(loan['borrower_id'], loan['loan_id'], key)[:16]}",
            "loan_id": loan["loan_id"],
            "amount_cents": amount,
            "payment_date": on.isoformat(),
            "status": "scheduled",
            "idempotency_key": key,
            "created_at": self._now().isoformat(timespec="seconds"),
        }
        created = self._store.put_payment_if_absent(payment)
        if not created:
            existing = self._store.get_payment(payment["borrower_id"], payment["payment_id"])
            if existing is None or (
                existing["amount_cents"],
                existing["payment_date"],
            ) != (amount, on.isoformat()):
                raise ToolError(
                    "idempotency_conflict",
                    "This idempotency_key was already used for a different payment. "
                    "Use a new key for a new payment, or repeat the original amount and date.",
                )
            payment = existing
        return {
            "payment_id": payment["payment_id"],
            "loan_id": payment["loan_id"],
            "status": payment["status"],
            "amount_cents": payment["amount_cents"],
            "payment_date": payment["payment_date"],
            "idempotent_replay": not created,
        }

    def request_hardship_plan(
        self,
        borrower_id: Any,
        loan_id: Any,
        months_requested: Any,
        reason: Any,
        idempotency_key: Any,
    ) -> dict[str, Any]:
        loan = self._loan(borrower_id, loan_id)
        months = _integer("months_requested", months_requested, 1, MAX_HARDSHIP_MONTHS)
        key = _text(
            "idempotency_key",
            idempotency_key,
            IDEMPOTENCY_KEY,
            "hardship-2026-12-01-a1b2c3",
        )
        if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON_CHARS:
            raise ToolError(
                "invalid_arguments",
                f"reason must be 1 to {MAX_REASON_CHARS} characters of text.",
            )
        if loan["status"] == "paid_off":
            raise ToolError("loan_closed", f"Loan {loan['loan_id']} is already paid off.")

        request: Item = {
            "borrower_id": loan["borrower_id"],
            "request_id": f"H-{_digest(loan['borrower_id'], loan['loan_id'], key)[:10]}",
            "loan_id": loan["loan_id"],
            "months_requested": months,
            "reason": reason.strip(),
            "status": "pending",
            "idempotency_key": key,
            "created_at": self._now().isoformat(timespec="seconds"),
        }
        others = [
            other
            for other in self._store.list_hardship(loan["borrower_id"])
            if other["loan_id"] == loan["loan_id"]
            and other["status"] == "pending"
            and other["request_id"] != request["request_id"]
        ]
        if others:
            raise ToolError(
                "already_pending",
                f"Loan {loan['loan_id']} already has pending hardship request {others[0]['request_id']}. "
                "A specialist has to decide it before another can be filed.",
            )
        created = self._store.put_hardship_if_absent(request)
        if not created:
            request = self._store.get_hardship(request["borrower_id"], request["request_id"]) or request
        return {
            "request_id": request["request_id"],
            "loan_id": request["loan_id"],
            "status": request["status"],
            "months_requested": request["months_requested"],
            "loan_status": loan["status"],
            "idempotent_replay": not created,
        }

    def approve_hardship_plan(self, borrower_id: Any, request_id: Any, approver_id: Any) -> dict[str, Any]:
        borrower = _text("borrower_id", borrower_id, BORROWER_ID, "B-1001")
        request = _text("request_id", request_id, REQUEST_ID, "H-3f9a12bc04")
        approver = _text("approver_id", approver_id, USER_ID, "the caller's user id")
        outcome = self._store.approve_hardship(borrower, request, approver, self._now().isoformat(timespec="seconds"))
        if outcome == "not_found":
            raise ToolError("not_found", f"Borrower {borrower} has no hardship request {request}.")
        if outcome == "not_pending":
            raise ToolError("not_pending", f"Hardship request {request} has already been decided.")
        if outcome == "loan_closed":
            raise ToolError("loan_closed", f"The loan for hardship request {request} is closed.")
        approved = self._store.get_hardship(borrower, request)
        assert approved is not None
        return {
            "request_id": request,
            "loan_id": approved["loan_id"],
            "status": "approved",
            "loan_status": "hardship_plan",
            "months_deferred": approved["months_requested"],
        }
