"""The production engine: Amazon Bedrock Guardrails through the ApplyGuardrail API."""

from __future__ import annotations

from typing import Any, Literal

from servicing.guardrails.base import Finding, GuardrailResult, Source

_ACTIONS: dict[str, Literal["ANONYMIZED", "BLOCKED"]] = {"ANONYMIZED": "ANONYMIZED", "BLOCKED": "BLOCKED"}


class BedrockGuardrail:
    def __init__(self, client: Any, guardrail_id: str, guardrail_version: str) -> None:
        self._client = client
        self._id = guardrail_id
        self._version = guardrail_version

    def apply(self, text: str, source: Source) -> GuardrailResult:
        response = self._client.apply_guardrail(
            guardrailIdentifier=self._id,
            guardrailVersion=self._version,
            source=source,
            content=[{"text": {"text": text}}],
        )
        findings: list[Finding] = []
        for assessment in response.get("assessments", []):
            sensitive = assessment.get("sensitiveInformationPolicy", {})
            for entity in sensitive.get("piiEntities", []):
                if entity.get("action") in _ACTIONS:
                    findings.append(Finding("pii", entity["type"], _ACTIONS[entity["action"]]))
            for regex in sensitive.get("regexes", []):
                if regex.get("action") in _ACTIONS:
                    findings.append(
                        Finding(
                            "regex",
                            regex.get("name", "regex"),
                            _ACTIONS[regex["action"]],
                        )
                    )
            for topic in assessment.get("topicPolicy", {}).get("topics", []):
                if topic.get("action") == "BLOCKED":
                    findings.append(Finding("topic", topic["name"], "BLOCKED"))
            for word in assessment.get("wordPolicy", {}).get("customWords", []):
                if word.get("action") == "BLOCKED":
                    findings.append(Finding("word", word["match"], "BLOCKED"))

        if response.get("action") != "GUARDRAIL_INTERVENED":
            return GuardrailResult("NONE", text, ())
        outputs = response.get("outputs", [])
        replaced = outputs[0]["text"] if outputs else text
        if any(finding.action == "BLOCKED" for finding in findings):
            return GuardrailResult("BLOCKED", replaced, tuple(findings))
        return GuardrailResult("ANONYMIZED", replaced, tuple(findings))
