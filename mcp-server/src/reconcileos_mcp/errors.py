"""Typed internal failures that map to fixed contract error codes."""

from __future__ import annotations


class ToolFailure(Exception):
    """A safe, typed tool failure. The message is never surfaced to clients."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
