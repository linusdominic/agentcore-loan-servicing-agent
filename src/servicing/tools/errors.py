"""Errors a tool returns to the model as data, not as a crash."""

from __future__ import annotations


class ToolError(Exception):
    """A refusal the caller can act on. `message` is written for the model to read."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def as_result(self) -> dict[str, object]:
        return {"error": {"code": self.code, "message": self.message}}
