"""What a guardrail returns, whichever engine evaluated it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

Source = Literal["INPUT", "OUTPUT"]
Action = Literal["NONE", "ANONYMIZED", "BLOCKED"]


@dataclass(frozen=True)
class Finding:
    policy: Literal["pii", "regex", "topic", "word"]
    name: str
    action: Literal["ANONYMIZED", "BLOCKED"]

    def as_dict(self) -> dict[str, str]:
        return {"policy": self.policy, "name": self.name, "action": self.action}


@dataclass(frozen=True)
class GuardrailResult:
    action: Action
    # The text to use from here on: masked if anything was anonymized, the blocked
    # message if the content was blocked, otherwise the original.
    text: str
    findings: tuple[Finding, ...] = ()

    @property
    def blocked(self) -> bool:
        return self.action == "BLOCKED"

    @property
    def masked_count(self) -> int:
        return sum(1 for finding in self.findings if finding.action == "ANONYMIZED")


class Guardrail(Protocol):
    def apply(self, text: str, source: Source) -> GuardrailResult: ...
