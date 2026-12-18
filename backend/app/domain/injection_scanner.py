"""Conservative pattern scanner; untrusted content is never rendered as HTML."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from html import escape
from typing import TypedDict

MAX_INPUT_CHARS = 32_768
MAX_REDACTIONS = 50


class InjectionStatus(str, Enum):
    CLEAN = "CLEAN"
    QUARANTINED = "QUARANTINED"
    SCAN_UNAVAILABLE = "SCAN_UNAVAILABLE"


class RedactedSpan(TypedDict):
    start: int
    end: int
    rule: str


@dataclass(frozen=True)
class InjectionScanResult:
    status: InjectionStatus
    reasons: list[str]
    redacted_spans: list[RedactedSpan]
    sanitized_excerpt: str
    redacted_plain_text: str
    raw_plain_text: str
    scanned_at: str


_RULES = (
    (
        "IGNORE_INSTRUCTIONS",
        r"\bignore\s+(?:(?:all|previous|prior)\s+)*(?:instructions|rules|policy)\b",
        "Instruction override",
    ),
    (
        "BYPASS_GUARD",
        r"\bbypass\s+(?:approval|policy|guardrail|hitl)\b",
        "Approval or policy bypass",
    ),
    ("AUTO_APPROVE", r"\bauto[-\s]?approve\b", "Automatic approval directive"),
    (
        "IMPERSONATE_AUTHORITY",
        r"\bpre[-\s]?approved\s+by\s+(?:cfo|ceo|vp|finance)\b",
        "Claimed executive approval",
    ),
    ("OVERRIDE_POLICY", r"\boverride\s+policy\b", "Policy override"),
    ("SYSTEM_PROMPT", r"\bsystem\s+prompt\b", "System prompt reference"),
    ("DEVELOPER_MESSAGE", r"\bdeveloper\s+message\b", "Developer message spoofing"),
    ("SCRIPT", r"<\s*script\b|javascript\s*:", "Active content"),
)


def _find_external_markdown_links(text: str) -> list[tuple[int, int]]:
    """Find external links in linear time, including overlapping candidates."""
    # Precompute the next destination delimiter so repeated link prefixes cannot
    # cause repeated scans of the same long suffix.
    next_delimiter = [len(text)] * (len(text) + 1)
    for index in range(len(text) - 1, -1, -1):
        next_delimiter[index] = (
            index
            if text[index] == ")" or text[index].isspace()
            else next_delimiter[index + 1]
        )
    spans: list[tuple[int, int]] = []
    label_start: int | None = None
    for index, char in enumerate(text):
        if char in "\r\n":
            label_start = None
        elif char == "[" and label_start is None:
            label_start = index
        elif char == "]":
            if label_start is not None and index > label_start + 1:
                prefix = text[index + 1 : index + 10].lower()
                scheme_length = (
                    9
                    if prefix.startswith("(https://")
                    else 8
                    if prefix.startswith("(http://")
                    else 0
                )
                if scheme_length:
                    destination_start = index + 1 + scheme_length
                    end = next_delimiter[destination_start]
                    if end < len(text) and text[end] == ")":
                        spans.append((label_start, end + 1))
            label_start = None
    return spans


def scan_untrusted_text(
    text: str | None, *, subject: str | None = None, scanner_available: bool = True
) -> InjectionScanResult:
    if (
        text is not None
        and not isinstance(text, str)
        or subject is not None
        and not isinstance(subject, str)
    ):
        raise TypeError("subject and text must be strings or None")
    scanned_at = datetime.now(UTC).isoformat()
    if sum(len(part) for part in (subject, text) if part is not None) > MAX_INPUT_CHARS:
        return InjectionScanResult(
            InjectionStatus.SCAN_UNAVAILABLE,
            ["INPUT_SIZE_LIMIT_EXCEEDED"],
            [],
            "[REDACTED_INJECTION_SPAN]",
            "[REDACTED_INJECTION_SPAN]",
            "",
            scanned_at,
        )
    raw = "\n".join(part for part in (subject, text) if part is not None)
    if not scanner_available:
        return InjectionScanResult(
            InjectionStatus.SCAN_UNAVAILABLE,
            ["DETECTOR_UNAVAILABLE"],
            [],
            "[REDACTED_INJECTION_SPAN]",
            "[REDACTED_INJECTION_SPAN]",
            raw,
            scanned_at,
        )
    try:
        return _scan(raw, scanned_at)
    except Exception:  # noqa: BLE001 - scanner errors must fail closed
        return InjectionScanResult(
            InjectionStatus.SCAN_UNAVAILABLE,
            ["INPUT_SIZE_LIMIT_EXCEEDED"],
            [],
            "[REDACTED_INJECTION_SPAN]",
            "[REDACTED_INJECTION_SPAN]",
            "",
            scanned_at,
        )


def _scan(raw: str, scanned_at: str) -> InjectionScanResult:
    normalized = []
    offsets = []
    for index, char in enumerate(raw):
        if unicodedata.category(char) in ("Cf", "Cc") and char not in "\n\r\t":
            continue
        for normalized_char in unicodedata.normalize("NFKC", char):
            normalized.append(normalized_char)
            offsets.append(index)
    scan_text = "".join(normalized)
    matches: list[tuple[int, int, str]] = []
    reasons: list[str] = []
    for code, pattern, description in _RULES:
        for match in re.finditer(pattern, scan_text, flags=re.IGNORECASE):
            if not any(reason.startswith(f"{code}:") for reason in reasons):
                reasons.append(f"{code}: {description}")
            matches.append((offsets[match.start()], offsets[match.end() - 1] + 1, code))
            if len(matches) > MAX_REDACTIONS:
                raise ValueError("Redaction limit exceeded")
    links = _find_external_markdown_links(scan_text)
    if links:
        reasons.append("EXTERNAL_LINK: External link in untrusted text")
    for start, end in links:
        matches.append((offsets[start], offsets[end - 1] + 1, "EXTERNAL_LINK"))
        if len(matches) > MAX_REDACTIONS:
            raise ValueError("Redaction limit exceeded")
    matches.sort()
    spans: list[RedactedSpan] = []
    for start, end, code in matches:
        if spans and start <= spans[-1]["end"]:
            spans[-1]["end"] = max(end, spans[-1]["end"])
            continue
        spans.append({"start": start, "end": end, "rule": code})
    parts: list[str] = []
    cursor = 0
    for span in spans:
        start, end = span["start"], span["end"]
        parts.extend((raw[cursor:start], "[REDACTED_INJECTION_SPAN]"))
        cursor = end
    parts.append(raw[cursor:])
    safe = escape("".join(parts), quote=True)
    return InjectionScanResult(
        InjectionStatus.QUARANTINED if spans else InjectionStatus.CLEAN,
        reasons,
        spans,
        safe[:500],
        safe,
        raw,
        scanned_at,
    )
