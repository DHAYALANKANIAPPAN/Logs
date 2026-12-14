import re

PATTERNS = (
    re.compile(r"(?i)\bbearer[ \t]+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"""(?ix)\b(?:api[_-]?key|(?:access|refresh|auth|session)[_-]?token|token|secret|password|passwd|database_url|authorization|cookie)\b["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|[^,\s;}]+)"""),
    re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"),
    re.compile(r"\b[A-Fa-f0-9]{24,}\b"),
    re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z0-9+/=_-]{36,})(?![A-Za-z0-9])"),
)


def redact(text: str) -> str:
    for pattern in PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text.replace("\x00", "")


def redact_logs(logs: list[str]) -> list[str]:
    return [redact(line)[:300] for line in logs[:20]]
