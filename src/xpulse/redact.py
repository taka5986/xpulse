"""Strip credential-shaped substrings before anything is printed or stored in a report."""

import re

_BEARER = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_ASSIGNED = re.compile(
    r"(?i)\b(access_token|refresh_token|client_secret|code_verifier|authorization|api_key)"
    r"(\s*[:=]\s*)([^\s&,;]+)"
)


def redact(text: str) -> str:
    cleaned = _BEARER.sub(r"\1[redacted]", text)
    return _ASSIGNED.sub(r"\1\2[redacted]", cleaned)
