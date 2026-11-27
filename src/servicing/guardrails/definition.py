"""The guardrail definition file, `guardrail/guardrail.json`.

Terraform builds the Bedrock guardrail from this file (infra/modules/guardrail) and the
local engine evaluates the same file, so there is one place where the masked entities,
the denied topics and the blocked words are written down.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Built-in Bedrock PII entity types the local engine has a detector for. The
# definition may only use these, so the two engines cover the same entities.
SUPPORTED_PII_TYPES = frozenset({"US_SOCIAL_SECURITY_NUMBER", "CREDIT_DEBIT_CARD_NUMBER", "EMAIL", "PHONE"})
PII_ACTIONS = frozenset({"ANONYMIZE", "BLOCK"})
KEYS = frozenset(
    {
        "name",
        "description",
        "blocked_input_message",
        "blocked_output_message",
        "pii_entities",
        "regexes",
        "denied_topics",
        "blocked_words",
    }
)


class GuardrailDefinitionError(ValueError):
    pass


@dataclass(frozen=True)
class PiiEntity:
    type: str
    action: str


@dataclass(frozen=True)
class RegexEntity:
    name: str
    description: str
    pattern: str
    action: str


@dataclass(frozen=True)
class DeniedTopic:
    name: str
    definition: str
    examples: tuple[str, ...]


@dataclass(frozen=True)
class GuardrailDefinition:
    name: str
    description: str
    blocked_input_message: str
    blocked_output_message: str
    pii_entities: tuple[PiiEntity, ...]
    regexes: tuple[RegexEntity, ...]
    denied_topics: tuple[DeniedTopic, ...]
    blocked_words: tuple[str, ...]


def parse_definition(raw: dict[str, Any]) -> GuardrailDefinition:
    if set(raw) != KEYS:
        raise GuardrailDefinitionError(f"definition keys must be exactly {sorted(KEYS)}")
    pii = tuple(PiiEntity(entry["type"], entry["action"]) for entry in raw["pii_entities"])
    for entity in pii:
        if entity.type not in SUPPORTED_PII_TYPES:
            raise GuardrailDefinitionError(f"PII type {entity.type} has no local detector")
        if entity.action not in PII_ACTIONS:
            raise GuardrailDefinitionError(f"PII action {entity.action} is not ANONYMIZE or BLOCK")
    regexes = tuple(
        RegexEntity(entry["name"], entry["description"], entry["pattern"], entry["action"]) for entry in raw["regexes"]
    )
    for regex in regexes:
        if regex.action not in PII_ACTIONS:
            raise GuardrailDefinitionError(f"regex action {regex.action} is not ANONYMIZE or BLOCK")
        if "(?<" in regex.pattern or "(?=" in regex.pattern or "(?!" in regex.pattern:
            raise GuardrailDefinitionError(f"regex {regex.name}: lookaround is not supported by Bedrock Guardrails")
        re.compile(regex.pattern)
    topics = tuple(
        DeniedTopic(entry["name"], entry["definition"], tuple(entry["examples"])) for entry in raw["denied_topics"]
    )
    for topic in topics:
        # Bedrock limits: up to five examples of up to 100 characters, definition up to 200.
        if not 1 <= len(topic.examples) <= 5 or any(not 1 <= len(example) <= 100 for example in topic.examples):
            raise GuardrailDefinitionError(f"topic {topic.name}: one to five examples of at most 100 characters")
        if len(topic.definition) > 200:
            raise GuardrailDefinitionError(f"topic {topic.name}: definition is longer than 200 characters")
    return GuardrailDefinition(
        name=raw["name"],
        description=raw["description"],
        blocked_input_message=raw["blocked_input_message"],
        blocked_output_message=raw["blocked_output_message"],
        pii_entities=pii,
        regexes=regexes,
        denied_topics=topics,
        blocked_words=tuple(raw["blocked_words"]),
    )


def load_definition(path: Path) -> GuardrailDefinition:
    return parse_definition(json.loads(path.read_text()))
