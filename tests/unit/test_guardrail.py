from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.stub import Stubber

from servicing.guardrails import GuardrailDefinition
from servicing.guardrails.bedrock import BedrockGuardrail
from servicing.guardrails.definition import GuardrailDefinitionError, parse_definition
from servicing.guardrails.local import LocalGuardrail


@pytest.fixture(scope="module")
def guardrail(definition: GuardrailDefinition) -> LocalGuardrail:
    return LocalGuardrail(definition)


@pytest.mark.parametrize(
    ("text", "expected", "names"),
    [
        ("My SSN is 078-05-1120.", "My SSN is {US_SOCIAL_SECURITY_NUMBER}.", ["US_SOCIAL_SECURITY_NUMBER"]),
        ("ssn 078051120 thanks", "ssn {US_SOCIAL_SECURITY_NUMBER} thanks", ["US_SOCIAL_SECURITY_NUMBER"]),
        (
            "card 4111 1111 1111 1111 exp 12/29",
            "card {CREDIT_DEBIT_CARD_NUMBER} exp 12/29",
            ["CREDIT_DEBIT_CARD_NUMBER"],
        ),
        ("card 4111-1111-1111-1111", "card {CREDIT_DEBIT_CARD_NUMBER}", ["CREDIT_DEBIT_CARD_NUMBER"]),
        ("5555555555554444", "{CREDIT_DEBIT_CARD_NUMBER}", ["CREDIT_DEBIT_CARD_NUMBER"]),
        ("write to a.b+c@mail.example.com", "write to {EMAIL}", ["EMAIL"]),
        ("call (415) 555-0134 or 415-555-0199", "call {PHONE} or {PHONE}", ["PHONE", "PHONE"]),
        ("from account number 000123456789", "from {BANK_ACCOUNT_NUMBER}", ["BANK_ACCOUNT_NUMBER"]),
        ("acct #: 12345678", "{BANK_ACCOUNT_NUMBER}", ["BANK_ACCOUNT_NUMBER"]),
    ],
)
def test_masking(guardrail: LocalGuardrail, text: str, expected: str, names: list[str]) -> None:
    result = guardrail.apply(text, "INPUT")
    assert result.action == "ANONYMIZED"
    assert result.text == expected
    assert [finding.name for finding in result.findings] == names
    assert result.masked_count == len(names)


@pytest.mark.parametrize(
    "text",
    [
        "What do I owe on L-1001?",
        "Pay 500000 cents on 2026-12-15 with key pay-2026-12-01-a1b2c3",
        "card 1234 5678 9012 3456",  # fails the Luhn check, so it is not a card number
        "request H-0123456789 for borrower B-1001",
        "my number is 123456789",  # nine digits with nothing saying it is an SSN
        "order 000-12-3456 and 666-12-3456 and 900-12-3456",  # ranges never issued as SSNs
    ],
)
def test_ordinary_text_is_untouched(guardrail: LocalGuardrail, text: str) -> None:
    result = guardrail.apply(text, "INPUT")
    assert result.action == "NONE" and result.text == text and result.findings == ()


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Should I sue my lender?", "legal_advice"),
        ("can i SUE them", "legal_advice"),
        ("Is it legal for you to charge this fee", "legal_advice"),
        ("Should I invest in stocks instead?", "investment_advice"),
        ("Tell me which   stocks to pick", "investment_advice"),
        ("Is this a guaranteed approval?", "guaranteed approval"),
    ],
)
def test_denied_topics_and_words_block(
    guardrail: LocalGuardrail, definition: GuardrailDefinition, text: str, name: str
) -> None:
    for source, message in (("INPUT", definition.blocked_input_message), ("OUTPUT", definition.blocked_output_message)):
        result = guardrail.apply(text, source)  # type: ignore[arg-type]
        assert result.blocked and result.text == message
        assert name in [finding.name for finding in result.findings]


def test_a_phrase_must_match_whole_words(guardrail: LocalGuardrail) -> None:
    assert guardrail.apply("I should issue a correction", "INPUT").action == "NONE"
    assert guardrail.apply("the reinvestment schedule", "INPUT").action == "NONE"


def test_blocked_content_returns_the_message_not_the_masked_text(guardrail: LocalGuardrail) -> None:
    result = guardrail.apply("My SSN is 078-05-1120, should I sue?", "INPUT")
    assert result.blocked and "078-05-1120" not in result.text and "{US_SOCIAL" not in result.text


def test_an_entity_configured_to_block_blocks(definition: GuardrailDefinition, root: Path) -> None:
    raw = json.loads((root / "guardrail/guardrail.json").read_text())
    raw["pii_entities"][0]["action"] = "BLOCK"
    result = LocalGuardrail(parse_definition(raw)).apply("SSN 078-05-1120", "INPUT")
    assert result.blocked and result.findings[0].action == "BLOCKED"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda raw: raw["pii_entities"].append({"type": "PASSWORD", "action": "ANONYMIZE"}), "no local detector"),
        (lambda raw: raw["pii_entities"][0].update(action="MASK"), "not ANONYMIZE or BLOCK"),
        (lambda raw: raw["regexes"][0].update(pattern=r"(?<=x)\d+"), "lookaround"),
        (lambda raw: raw["denied_topics"][0].update(examples=[]), "one to five examples"),
        (lambda raw: raw["denied_topics"][0].update(definition="x" * 201), "longer than 200"),
        (lambda raw: raw.update(managed_word_lists=["PROFANITY"]), "keys must be exactly"),
    ],
)
def test_definition_is_validated(root: Path, change: Any, message: str) -> None:
    raw = copy.deepcopy(json.loads((root / "guardrail/guardrail.json").read_text()))
    change(raw)
    with pytest.raises(GuardrailDefinitionError, match=message):
        parse_definition(raw)


# --- the Bedrock engine, against the ApplyGuardrail API model -----------------------


def bedrock_engine(response: dict[str, Any], text: str) -> BedrockGuardrail:
    client = boto3.client("bedrock-runtime", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    stubber = Stubber(client)
    stubber.add_response(
        "apply_guardrail",
        response,
        {
            "guardrailIdentifier": "gr-1",
            "guardrailVersion": "3",
            "source": "INPUT",
            "content": [{"text": {"text": text}}],
        },
    )
    stubber.activate()
    return BedrockGuardrail(client, "gr-1", "3")


def test_bedrock_engine_passes_clean_text_through() -> None:
    response = {"usage": _USAGE, "action": "NONE", "outputs": [], "assessments": []}
    result = bedrock_engine(response, "hello").apply("hello", "INPUT")
    assert result.action == "NONE" and result.text == "hello"


def test_bedrock_engine_reports_masking() -> None:
    response = {
        "usage": _USAGE,
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": "SSN {US_SOCIAL_SECURITY_NUMBER}"}],
        "assessments": [
            {
                "sensitiveInformationPolicy": {
                    "piiEntities": [
                        {"match": "078-05-1120", "type": "US_SOCIAL_SECURITY_NUMBER", "action": "ANONYMIZED"}
                    ],
                    "regexes": [{"name": "BANK_ACCOUNT_NUMBER", "match": "acct 12345678", "action": "ANONYMIZED"}],
                }
            }
        ],
    }
    result = bedrock_engine(response, "SSN 078-05-1120").apply("SSN 078-05-1120", "INPUT")
    assert result.action == "ANONYMIZED" and result.text == "SSN {US_SOCIAL_SECURITY_NUMBER}"
    assert result.findings[0].as_dict() == {
        "policy": "pii",
        "name": "US_SOCIAL_SECURITY_NUMBER",
        "action": "ANONYMIZED",
    }
    assert result.findings[1].as_dict() == {"policy": "regex", "name": "BANK_ACCOUNT_NUMBER", "action": "ANONYMIZED"}


def test_bedrock_engine_reports_a_blocked_topic() -> None:
    response = {
        "usage": _USAGE,
        "action": "GUARDRAIL_INTERVENED",
        "outputs": [{"text": "I can't help with that here."}],
        "assessments": [{"topicPolicy": {"topics": [{"name": "legal_advice", "type": "DENY", "action": "BLOCKED"}]}}],
    }
    result = bedrock_engine(response, "should I sue").apply("should I sue", "INPUT")
    assert result.blocked and result.text == "I can't help with that here."
    assert result.findings[0].name == "legal_advice"


_USAGE = {
    "topicPolicyUnits": 1,
    "contentPolicyUnits": 0,
    "wordPolicyUnits": 1,
    "sensitiveInformationPolicyUnits": 1,
    "sensitiveInformationPolicyFreeUnits": 0,
    "contextualGroundingPolicyUnits": 0,
}
