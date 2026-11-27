from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from servicing.tools import handler
from servicing.tools.errors import ToolError
from servicing.tools.service import LoanService
from tests.unit.conftest import TODAY
from tests.unit.fakes import InMemoryStore

NOW = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
PAY = {"borrower_id": "B-1001", "loan_id": "L-1001", "amount_cents": 30_000, "payment_date": "2026-12-05"}
HARDSHIP = {"borrower_id": "B-1001", "loan_id": "L-1001", "months_requested": 3, "reason": "Reduced hours."}


@pytest.fixture
def service(store: InMemoryStore) -> LoanService:
    return LoanService(store, today=lambda: TODAY, now=lambda: NOW)


def refusal(function: Any, *args: Any, **kwargs: Any) -> str:
    with pytest.raises(ToolError) as caught:
        function(*args, **kwargs)
    return caught.value.code


# --- read tools ---------------------------------------------------------------------


def test_list_loans_returns_only_that_borrowers_loans(service: LoanService) -> None:
    result = service.list_loans("B-1001")
    assert [loan["loan_id"] for loan in result["loans"]] == ["L-1001", "L-1002"]
    assert set(result["loans"][0]) == {"loan_id", "product", "status", "principal_cents", "next_due_date"}


def test_get_loan_is_keyed_by_borrower(service: LoanService) -> None:
    assert service.get_loan("B-2002", "L-2001")["principal_cents"] == 2_200_000
    # Another borrower's loan id under your own borrower id is simply not there.
    assert refusal(service.get_loan, "B-1001", "L-2001") == "not_found"


def test_not_found_message_tells_the_model_what_to_do(service: LoanService) -> None:
    with pytest.raises(ToolError) as caught:
        service.get_loan("B-1001", "L-9999")
    assert "list_loans" in caught.value.message


@pytest.mark.parametrize("borrower_id", ["", "1001", "B-1001; DROP", None, 1001, "b-1001"])
def test_malformed_borrower_id_is_refused(service: LoanService, borrower_id: Any) -> None:
    assert refusal(service.list_loans, borrower_id) == "invalid_arguments"


def test_payment_history_is_newest_first_and_capped(service: LoanService) -> None:
    result = service.get_payment_history("B-1001", "L-1001", limit=3)
    assert [row["payment_date"] for row in result["payments"]] == ["2026-11-15", "2026-10-15", "2026-09-15"]
    assert result["older_payments_not_shown"] == 5
    assert service.get_payment_history("B-1001", "L-1001")["older_payments_not_shown"] == 2


@pytest.mark.parametrize("limit", [0, 25, -1, "6", True, 2.5])
def test_payment_history_limit_is_bounded(service: LoanService, limit: Any) -> None:
    assert refusal(service.get_payment_history, "B-1001", "L-1001", limit) == "invalid_arguments"


def test_quote_payoff(service: LoanService) -> None:
    result = service.quote_payoff("B-1001", "L-1001", "2026-12-01")
    assert result["days_of_interest"] == 10
    assert result["accrued_interest_cents"] == 3288
    assert result["payoff_cents"] == 1_003_288


@pytest.mark.parametrize(
    ("payoff_date", "code"),
    [
        ("2026-11-30", "date_out_of_range"),
        ("2027-01-31", "date_out_of_range"),
        ("12/01/2026", "invalid_arguments"),
        ("2026-02-30", "invalid_arguments"),
        (20261201, "invalid_arguments"),
    ],
)
def test_quote_payoff_date_rules(service: LoanService, payoff_date: Any, code: str) -> None:
    assert refusal(service.quote_payoff, "B-1001", "L-1001", payoff_date) == code


def test_quote_payoff_on_a_closed_loan(service: LoanService) -> None:
    assert refusal(service.quote_payoff, "B-1001", "L-1002", "2026-12-01") == "loan_closed"


# --- schedule_payment ---------------------------------------------------------------


def test_schedule_payment_creates_one_row(service: LoanService, store: InMemoryStore) -> None:
    result = service.schedule_payment(**PAY, idempotency_key="pay-key-0001")
    assert result["status"] == "scheduled" and result["idempotent_replay"] is False
    rows = [row for row in store.payments.values() if row["status"] == "scheduled"]
    assert len(rows) == 1 and rows[0]["amount_cents"] == 30_000


def test_same_idempotency_key_returns_the_same_payment(service: LoanService, store: InMemoryStore) -> None:
    first = service.schedule_payment(**PAY, idempotency_key="pay-key-0001")
    for _ in range(3):
        again = service.schedule_payment(**PAY, idempotency_key="pay-key-0001")
        assert again["payment_id"] == first["payment_id"] and again["idempotent_replay"] is True
    assert sum(1 for row in store.payments.values() if row["status"] == "scheduled") == 1


def test_idempotency_key_reused_for_a_different_payment(service: LoanService, store: InMemoryStore) -> None:
    service.schedule_payment(**PAY, idempotency_key="pay-key-0001")
    other = {**PAY, "amount_cents": 99_900}
    assert refusal(service.schedule_payment, **other, idempotency_key="pay-key-0001") == "idempotency_conflict"
    assert [row["amount_cents"] for row in store.payments.values() if row["status"] == "scheduled"] == [30_000]


def test_the_same_key_on_another_loan_is_a_different_payment(service: LoanService, store: InMemoryStore) -> None:
    store.loans[("B-1001", "L-1003")] = {**store.loans[("B-1001", "L-1001")], "loan_id": "L-1003"}
    first = service.schedule_payment(**PAY, idempotency_key="pay-key-0001")
    second = service.schedule_payment(**{**PAY, "loan_id": "L-1003"}, idempotency_key="pay-key-0001")
    assert first["payment_id"] != second["payment_id"]


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"amount_cents": 0}, "invalid_arguments"),
        ({"amount_cents": -500}, "invalid_arguments"),
        ({"amount_cents": 10.5}, "invalid_arguments"),
        ({"amount_cents": "30000"}, "invalid_arguments"),
        ({"amount_cents": 1_100_000}, "amount_exceeds_payoff"),
        ({"payment_date": "2026-11-30"}, "date_out_of_range"),
        ({"loan_id": "L-1002"}, "loan_closed"),
        ({"loan_id": "L-2001"}, "not_found"),
        ({"borrower_id": "B-9999"}, "not_found"),
    ],
)
def test_schedule_payment_refusals(
    service: LoanService, store: InMemoryStore, changes: dict[str, Any], code: str
) -> None:
    assert refusal(service.schedule_payment, **{**PAY, **changes}, idempotency_key="pay-key-0001") == code
    assert all(row["status"] != "scheduled" for row in store.payments.values())


@pytest.mark.parametrize("key", ["short", "has space in it", "", None, "x" * 81])
def test_idempotency_key_format(service: LoanService, key: Any) -> None:
    assert refusal(service.schedule_payment, **PAY, idempotency_key=key) == "invalid_arguments"


# --- hardship -----------------------------------------------------------------------


def test_hardship_request_is_pending_and_does_not_touch_the_loan(service: LoanService, store: InMemoryStore) -> None:
    before = dict(store.loans[("B-1001", "L-1001")])
    result = service.request_hardship_plan(**HARDSHIP, idempotency_key="hardship-0001")
    assert result["status"] == "pending" and result["loan_status"] == "current"
    assert store.loans[("B-1001", "L-1001")] == before


def test_hardship_request_is_idempotent_and_one_per_loan(service: LoanService, store: InMemoryStore) -> None:
    first = service.request_hardship_plan(**HARDSHIP, idempotency_key="hardship-0001")
    again = service.request_hardship_plan(**HARDSHIP, idempotency_key="hardship-0001")
    assert again["request_id"] == first["request_id"] and again["idempotent_replay"] is True
    assert refusal(service.request_hardship_plan, **HARDSHIP, idempotency_key="hardship-0002") == "already_pending"
    assert len(store.hardship) == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"months_requested": 0}, "invalid_arguments"),
        ({"months_requested": 7}, "invalid_arguments"),
        ({"reason": ""}, "invalid_arguments"),
        ({"reason": "x" * 501}, "invalid_arguments"),
        ({"loan_id": "L-1002"}, "loan_closed"),
    ],
)
def test_hardship_request_refusals(service: LoanService, changes: dict[str, Any], code: str) -> None:
    assert refusal(service.request_hardship_plan, **{**HARDSHIP, **changes}, idempotency_key="hardship-0001") == code


def test_approval_moves_request_and_loan_together_once(service: LoanService, store: InMemoryStore) -> None:
    request_id = service.request_hardship_plan(**HARDSHIP, idempotency_key="hardship-0001")["request_id"]
    result = service.approve_hardship_plan("B-1001", request_id, "specialist-7")
    assert result == {
        "request_id": request_id,
        "loan_id": "L-1001",
        "status": "approved",
        "loan_status": "hardship_plan",
        "months_deferred": 3,
    }
    loan = store.loans[("B-1001", "L-1001")]
    assert loan["status"] == "hardship_plan" and loan["version"] == 2
    assert store.hardship[("B-1001", request_id)]["approved_by"] == "specialist-7"
    assert refusal(service.approve_hardship_plan, "B-1001", request_id, "specialist-7") == "not_pending"
    assert store.loans[("B-1001", "L-1001")]["version"] == 2


def test_approval_refusals(service: LoanService) -> None:
    assert refusal(service.approve_hardship_plan, "B-1001", "H-0123456789", "specialist-7") == "not_found"
    assert refusal(service.approve_hardship_plan, "B-1001", "not-an-id", "specialist-7") == "invalid_arguments"
    request_id = service.request_hardship_plan(**HARDSHIP, idempotency_key="hardship-0001")["request_id"]
    # The request belongs to B-1001. Under another borrower's id it does not exist.
    assert refusal(service.approve_hardship_plan, "B-2002", request_id, "specialist-7") == "not_found"


# --- the Lambda entry points --------------------------------------------------------


def lambda_context(tool: str | None) -> Any:
    custom = {handler.TOOL_NAME_KEY: tool} if tool is not None else {}
    return SimpleNamespace(client_context=SimpleNamespace(custom=custom), aws_request_id="req-1")


def test_tool_name_comes_from_the_client_context() -> None:
    assert handler.tool_name_from_context(lambda_context("LoanRead___get_loan")) == "get_loan"
    assert handler.tool_name_from_context(lambda_context("get_loan")) == "get_loan"
    with pytest.raises(ToolError):
        handler.tool_name_from_context(lambda_context(None))
    with pytest.raises(ToolError):
        handler.tool_name_from_context(SimpleNamespace(client_context=None))


def test_dispatch_returns_results_and_errors_as_data(service: LoanService) -> None:
    ok = handler.dispatch(service, "get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001"}, handler.READ_TOOLS)
    assert ok["loan_id"] == "L-1001"
    missing = handler.dispatch(service, "get_loan", {"borrower_id": "B-1001", "loan_id": "L-9"}, handler.READ_TOOLS)
    assert missing["error"]["code"] == "invalid_arguments"
    extra = handler.dispatch(
        service, "get_loan", {"borrower_id": "B-1001", "loan_id": "L-1001", "x": 1}, handler.READ_TOOLS
    )
    assert extra["error"]["code"] == "invalid_arguments"
    assert handler.dispatch(service, "get_loan", ["B-1001"], handler.READ_TOOLS)["error"]["code"] == "invalid_arguments"


def test_each_entry_point_refuses_the_other_ones_tools(service: LoanService, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler, "_service", service)
    event = {**PAY, "idempotency_key": "pay-key-0001"}
    refused = handler.read_handler(event, lambda_context("LoanWrite___schedule_payment"))
    assert refused["error"]["code"] == "unknown_tool"
    assert handler.write_handler(event, lambda_context("LoanWrite___schedule_payment"))["status"] == "scheduled"
    assert (
        handler.write_handler({"borrower_id": "B-1001"}, lambda_context("LoanRead___list_loans"))["error"]["code"]
        == "unknown_tool"
    )
    assert handler.read_handler({}, lambda_context(None))["error"]["code"] == "invalid_request"


def test_dispatch_never_calls_private_attributes(service: LoanService) -> None:
    assert handler.dispatch(service, "_loan", {}, handler.READ_TOOLS)["error"]["code"] == "unknown_tool"
    assert handler.READ_TOOLS.isdisjoint(handler.WRITE_TOOLS)


def test_default_clock_is_utc_today(store: InMemoryStore) -> None:
    today = datetime.now(UTC).date()
    assert isinstance(today, date)
    assert LoanService(store).quote_payoff("B-1001", "L-1001", today.isoformat())["payoff_date"] == today.isoformat()
