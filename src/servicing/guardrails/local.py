"""A deterministic engine for the guardrail definition.

It masks the built-in PII types with patterns of its own, applies the definition's
regexes as written, and blocks on a denied-topic example phrase or a blocked word.
Masked spans are replaced with `{TYPE}`, which is how Bedrock Guardrails anonymizes.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from servicing.guardrails.base import Finding, GuardrailResult, Source
from servicing.guardrails.definition import GuardrailDefinition


def _luhn(candidate: str) -> bool:
    digits = [int(char) for char in candidate if char.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for index, digit in enumerate(reversed(digits)):
        if index % 2 == 1:
            digit = digit * 2 - 9 if digit > 4 else digit * 2
        total += digit
    return total % 10 == 0


def _always(_: str) -> bool:
    return True


# pattern, and a check on the matched text that must also pass
BUILT_IN: dict[str, tuple[re.Pattern[str], Callable[[str], bool]]] = {
    "CREDIT_DEBIT_CARD_NUMBER": (
        re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])"),
        _luhn,
    ),
    "US_SOCIAL_SECURITY_NUMBER": (
        re.compile(
            r"(?<![\d-])(?!000|666|9\d\d)\d{3}[- ](?!00)\d{2}[- ](?!0000)\d{4}(?![\d-])"
            r"|(?i:(?<=ssn )|(?<=ssn: )|(?<=social security number )|(?<=social security number: ))\d{9}(?!\d)"
        ),
        _always,
    ),
    "EMAIL": (
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
        _always,
    ),
    "PHONE": (
        re.compile(r"(?<![\d-])(?:\+?1[ .-])?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?!\d)"),
        _always,
    ),
}
# Card numbers first: a card number contains shorter digit runs the other patterns could claim.
ORDER = ("CREDIT_DEBIT_CARD_NUMBER", "US_SOCIAL_SECURITY_NUMBER", "EMAIL", "PHONE")


def _normalise(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


class LocalGuardrail:
    def __init__(self, definition: GuardrailDefinition) -> None:
        self._definition = definition
        actions = {entity.type: entity.action for entity in definition.pii_entities}
        self._pii = [(name, *BUILT_IN[name], actions[name]) for name in ORDER if name in actions]
        self._regexes = [(regex.name, re.compile(regex.pattern), regex.action) for regex in definition.regexes]
        self._topics = [
            (topic.name, [_normalise(example) for example in topic.examples]) for topic in definition.denied_topics
        ]
        self._words = [(word, _normalise(word)) for word in definition.blocked_words]

    def apply(self, text: str, source: Source) -> GuardrailResult:
        findings: list[Finding] = []
        blocked = False

        normalised = f" {_normalise(text)} "
        for name, phrases in self._topics:
            if any(f" {phrase} " in normalised for phrase in phrases):
                findings.append(Finding("topic", name, "BLOCKED"))
                blocked = True
        for word, phrase in self._words:
            if f" {phrase} " in normalised:
                findings.append(Finding("word", word, "BLOCKED"))
                blocked = True

        masked = text
        detectors = [("pii", name, pattern, check, action) for name, pattern, check, action in self._pii]
        detectors += [("regex", name, pattern, _always, action) for name, pattern, action in self._regexes]
        for policy, name, pattern, check, action in detectors:

            def replace(
                match: re.Match[str],
                policy: str = policy,
                name: str = name,
                check: Callable[[str], bool] = check,
                action: str = action,
            ) -> str:
                nonlocal blocked
                if not check(match.group(0)):
                    return match.group(0)
                if action == "BLOCK":
                    blocked = True
                    findings.append(Finding(policy, name, "BLOCKED"))  # type: ignore[arg-type]
                    return match.group(0)
                findings.append(Finding(policy, name, "ANONYMIZED"))  # type: ignore[arg-type]
                return "{" + name + "}"

            masked = pattern.sub(replace, masked)

        if blocked:
            message = (
                self._definition.blocked_input_message if source == "INPUT" else self._definition.blocked_output_message
            )
            return GuardrailResult("BLOCKED", message, tuple(findings))
        if findings:
            return GuardrailResult("ANONYMIZED", masked, tuple(findings))
        return GuardrailResult("NONE", text, ())
