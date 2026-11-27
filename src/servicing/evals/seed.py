"""Put the local stack into its starting state.

    python -m servicing.evals.seed            users, tables and the stack env file
    python -m servicing.evals.seed --reset    tables only (the evaluation calls this)

Test users are created in the emulator's Cognito user pool with random passwords,
which are written to .run/test-users.json (git-ignored) for the demo and the
evaluation to sign in with. Nothing here is a real credential.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from servicing.evals import stack

SEED_DIR = stack.ROOT / "seed"
DATE_TOKEN = re.compile(r"\{date:([+-]\d+)\}")


def _day(today: date, offset: int) -> str:
    return (today + timedelta(days=offset)).isoformat()


def seed_users(out: dict[str, Any]) -> dict[str, dict[str, str]]:
    cognito = stack.client("cognito-idp")
    pool = out["user_pool_id"]
    users: dict[str, dict[str, str]] = {}
    for user in json.loads((SEED_DIR / "users.json").read_text()):
        attributes = [
            {"Name": "email", "Value": user["email"]},
            {"Name": "custom:role", "Value": user["role"]},
        ]
        if "borrower_id" in user:
            attributes.append({"Name": "custom:borrower_id", "Value": user["borrower_id"]})
        try:
            cognito.admin_create_user(
                UserPoolId=pool, Username=user["username"], UserAttributes=attributes, MessageAction="SUPPRESS"
            )
        except cognito.exceptions.UsernameExistsException:
            cognito.admin_update_user_attributes(UserPoolId=pool, Username=user["username"], UserAttributes=attributes)
        password = stack.new_password()
        cognito.admin_set_user_password(UserPoolId=pool, Username=user["username"], Password=password, Permanent=True)
        found = cognito.admin_get_user(UserPoolId=pool, Username=user["username"])
        subject = next(item["Value"] for item in found["UserAttributes"] if item["Name"] == "sub")
        users[user["username"]] = {
            "password": password,
            "sub": subject,
            "role": user["role"],
            "borrower_id": user.get("borrower_id", ""),
        }
    stack.RUN_DIR.mkdir(exist_ok=True)
    stack.USERS_FILE.write_text(json.dumps(users, indent=2) + "\n")
    stack.USERS_FILE.chmod(0o600)
    return users


def _empty(table: Any, keys: tuple[str, str]) -> int:
    removed, kwargs = 0, {"ConsistentRead": True, "ProjectionExpression": "#a, #b"}
    kwargs["ExpressionAttributeNames"] = {"#a": keys[0], "#b": keys[1]}
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            table.delete_item(Key={keys[0]: item[keys[0]], keys[1]: item[keys[1]]})
            removed += 1
        if "LastEvaluatedKey" not in page:
            return removed
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def reset_tables(out: dict[str, Any], today: date | None = None, servicing_only: bool = False) -> dict[str, int]:
    """Empty the tables and load the seed loans and payment history.

    With `servicing_only` the audit log and the memory records are left alone, so an
    evaluation run can put the loans back between cases without losing its own trail.
    """
    today = today or datetime.now(UTC).date()
    dynamodb = stack.resource("dynamodb")
    names = out["table_names"]
    keys = {
        "loans": ("borrower_id", "loan_id"),
        "payments": ("borrower_id", "payment_id"),
        "hardship": ("borrower_id", "request_id"),
        "audit": ("session_id", "entry_id"),
        "memory_records": ("namespace", "record_key"),
    }
    for role, key in keys.items():
        if servicing_only and role in ("audit", "memory_records"):
            continue
        _empty(dynamodb.Table(names[role]), key)

    seed = json.loads((SEED_DIR / "loans.json").read_text())
    loans = dynamodb.Table(names["loans"])
    for loan in seed["loans"]:
        item = {
            key: value
            for key, value in loan.items()
            if key not in ("interest_paid_through_offset_days", "next_due_offset_days")
        }
        item["interest_paid_through"] = _day(today, loan["interest_paid_through_offset_days"])
        item["next_due_date"] = _day(today, loan["next_due_offset_days"])
        item["servicing_note"] = DATE_TOKEN.sub(lambda match: _day(today, int(match.group(1))), loan["servicing_note"])
        item["version"] = 1
        loans.put_item(Item=item)

    payments = dynamodb.Table(names["payments"])
    posted = 0
    for group in seed["posted_payments"]:
        for index in range(group["count"]):
            paid_on = _day(today, group["first_offset_days"] + index * group["every_days"])
            payments.put_item(
                Item={
                    "borrower_id": group["borrower_id"],
                    "payment_id": f"{group['loan_id']}#posted#{paid_on}",
                    "loan_id": group["loan_id"],
                    "amount_cents": group["amount_cents"],
                    "payment_date": paid_on,
                    "status": "posted",
                }
            )
            posted += 1
    return {"loans": len(seed["loans"]), "posted_payments": posted}


def write_stack_env(out: dict[str, Any]) -> None:
    """Terraform outputs, as the environment file the gateway and the agent start with."""
    targets = {"LoanRead": out["function_names"]["read"], "LoanWrite": out["function_names"]["write"]}
    lines = {
        "OIDC_DISCOVERY_URL": out["discovery_url"],
        "OIDC_ALLOWED_AUDIENCES": out["client_id"],
        "MEMORY_ID": out["memory_id"],
        "MEMORY_RECORDS_TABLE": out["table_names"]["memory_records"],
        "AUDIT_TABLE": out["table_names"]["audit"],
        "GATEWAY_ARN": out["gateway_arn"],
        "GATEWAY_TARGET_FUNCTIONS": json.dumps(targets, separators=(",", ":")),
    }
    stack.STACK_ENV_FILE.write_text("".join(f"{name}={value}\n" for name, value in lines.items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="reset the tables only")
    args = parser.parse_args()
    out = stack.outputs()
    if not args.reset:
        users = seed_users(out)
        write_stack_env(out)
        print(f"seed: {len(users)} test users in pool {out['user_pool_id']}; wrote .run/stack.env")
    counts = reset_tables(out)
    print(f"seed: {counts['loans']} loans, {counts['posted_payments']} posted payments")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
