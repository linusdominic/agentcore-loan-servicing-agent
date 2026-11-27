"""Storage interface for the tools, and its DynamoDB implementation.

Every table is keyed by borrower id first. A caller that is only allowed to act for one
borrower cannot address another borrower's rows: the partition key is not theirs to
choose once the gateway policy has bound `borrower_id` to the token.

    loans     pk borrower_id, sk loan_id
    payments  pk borrower_id, sk payment_id   ("<loan_id>#<kind>#<id>")
    hardship  pk borrower_id, sk request_id
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal, Protocol

Item = dict[str, Any]
ApproveOutcome = Literal["approved", "not_found", "not_pending", "loan_closed"]


class Store(Protocol):
    def list_loans(self, borrower_id: str) -> list[Item]: ...

    def get_loan(self, borrower_id: str, loan_id: str) -> Item | None: ...

    def list_payments(self, borrower_id: str, loan_id: str) -> list[Item]: ...

    def get_payment(self, borrower_id: str, payment_id: str) -> Item | None: ...

    def put_payment_if_absent(self, payment: Item) -> bool: ...

    def get_hardship(self, borrower_id: str, request_id: str) -> Item | None: ...

    def list_hardship(self, borrower_id: str) -> list[Item]: ...

    def put_hardship_if_absent(self, request: Item) -> bool: ...

    def approve_hardship(
        self, borrower_id: str, request_id: str, approver_id: str, approved_at: str
    ) -> ApproveOutcome: ...


def _plain(value: Any) -> Any:
    """DynamoDB numbers come back as Decimal. Everything stored here is an integer."""
    if isinstance(value, Decimal):
        return int(value)
    if isinstance(value, dict):
        return {key: _plain(inner) for key, inner in value.items()}
    if isinstance(value, list):
        return [_plain(inner) for inner in value]
    return value


class DynamoStore:
    """`Store` over three DynamoDB tables. Writes are conditional; nothing is overwritten."""

    def __init__(self, resource: Any, loans_table: str, payments_table: str, hardship_table: str) -> None:
        self._client = resource.meta.client
        self._loans = resource.Table(loans_table)
        self._payments = resource.Table(payments_table)
        self._hardship = resource.Table(hardship_table)

    @staticmethod
    def _query(
        table: Any,
        borrower_id: str,
        sort_key: str | None = None,
        prefix: str | None = None,
    ) -> list[Item]:
        expression = "borrower_id = :b"
        values: Item = {":b": borrower_id}
        if sort_key and prefix is not None:
            expression += f" AND begins_with({sort_key}, :p)"
            values[":p"] = prefix
        items: list[Item] = []
        kwargs: Item = {
            "KeyConditionExpression": expression,
            "ExpressionAttributeValues": values,
            "ConsistentRead": True,
        }
        while True:
            page = table.query(**kwargs)
            items.extend(_plain(item) for item in page.get("Items", []))
            if "LastEvaluatedKey" not in page:
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    @staticmethod
    def _put_if_absent(table: Any, item: Item, sort_key: str) -> bool:
        try:
            table.put_item(Item=item, ConditionExpression=f"attribute_not_exists({sort_key})")
        except table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def list_loans(self, borrower_id: str) -> list[Item]:
        return self._query(self._loans, borrower_id)

    def get_loan(self, borrower_id: str, loan_id: str) -> Item | None:
        found = self._loans.get_item(Key={"borrower_id": borrower_id, "loan_id": loan_id}, ConsistentRead=True)
        return _plain(found["Item"]) if "Item" in found else None

    def list_payments(self, borrower_id: str, loan_id: str) -> list[Item]:
        return self._query(self._payments, borrower_id, "payment_id", f"{loan_id}#")

    def get_payment(self, borrower_id: str, payment_id: str) -> Item | None:
        found = self._payments.get_item(
            Key={"borrower_id": borrower_id, "payment_id": payment_id},
            ConsistentRead=True,
        )
        return _plain(found["Item"]) if "Item" in found else None

    def put_payment_if_absent(self, payment: Item) -> bool:
        return self._put_if_absent(self._payments, payment, "payment_id")

    def get_hardship(self, borrower_id: str, request_id: str) -> Item | None:
        found = self._hardship.get_item(
            Key={"borrower_id": borrower_id, "request_id": request_id},
            ConsistentRead=True,
        )
        return _plain(found["Item"]) if "Item" in found else None

    def list_hardship(self, borrower_id: str) -> list[Item]:
        return self._query(self._hardship, borrower_id)

    def put_hardship_if_absent(self, request: Item) -> bool:
        return self._put_if_absent(self._hardship, request, "request_id")

    def approve_hardship(self, borrower_id: str, request_id: str, approver_id: str, approved_at: str) -> ApproveOutcome:
        request = self.get_hardship(borrower_id, request_id)
        if request is None:
            return "not_found"
        if request["status"] != "pending":
            return "not_pending"
        # One transaction: the request leaves "pending" and the loan goes onto the plan,
        # or neither happens. Two approvals racing each other cannot both succeed.
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._hardship.name,
                            "Key": {
                                "borrower_id": borrower_id,
                                "request_id": request_id,
                            },
                            "UpdateExpression": "SET #s = :approved, approved_by = :who, approved_at = :at",
                            "ConditionExpression": "#s = :pending",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": {
                                ":approved": "approved",
                                ":pending": "pending",
                                ":who": approver_id,
                                ":at": approved_at,
                            },
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._loans.name,
                            "Key": {
                                "borrower_id": borrower_id,
                                "loan_id": request["loan_id"],
                            },
                            "UpdateExpression": "SET #s = :hardship, hardship_plan = :plan, version = version + :one",
                            "ConditionExpression": "attribute_exists(loan_id) AND #s <> :closed",
                            "ExpressionAttributeNames": {"#s": "status"},
                            "ExpressionAttributeValues": {
                                ":hardship": "hardship_plan",
                                ":closed": "paid_off",
                                ":one": 1,
                                ":plan": {
                                    "request_id": request_id,
                                    "months_deferred": request["months_requested"],
                                    "approved_at": approved_at,
                                },
                            },
                        }
                    },
                ]
            )
        except self._client.exceptions.TransactionCanceledException as cancelled:
            reasons = [reason.get("Code") for reason in cancelled.response.get("CancellationReasons", [])]
            if len(reasons) == 2 and reasons[0] == "None" and reasons[1] == "ConditionalCheckFailed":
                return "loan_closed"
            return "not_pending"
        return "approved"
