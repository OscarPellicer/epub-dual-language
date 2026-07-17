"""Safe diagnostics helpers. Credentials and private paths never leave this module."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable


_AUTH_RE = re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?[^\s,;}]+")
_KEY_RE = re.compile(r"(?i)\b(?:sk|sk-or|key|token)[-_][A-Za-z0-9_-]{8,}\b")
_ENV_KEY_RE = re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s,;}]+")
_WINDOWS_PATH_RE = re.compile(r"(?i)[A-Z]:\\Users\\[^\s\\/:]+(?:\\[^\s]*)*")
_POSIX_PATH_RE = re.compile(r"/home/[^\s/:]+(?:/[^\s]*)*")


def sanitize_diagnostics(text: str, secrets: Iterable[str] = ()) -> str:
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, "<redacted>")
    result = _AUTH_RE.sub(r"\1<redacted>", result)
    result = _ENV_KEY_RE.sub(r"\1<redacted>", result)
    result = _KEY_RE.sub("<redacted>", result)
    result = _WINDOWS_PATH_RE.sub("<path>", result)
    result = _POSIX_PATH_RE.sub("<path>", result)
    return result


@dataclass(frozen=True)
class Diagnostic:
    summary: str
    stage: str
    last_completed: int | None = None
    detail: str = ""

    def sanitized_text(self, secrets: Iterable[str] = ()) -> str:
        parts = [f"Summary: {self.summary}", f"Stage: {self.stage}"]
        if self.last_completed is not None:
            parts.append(f"Last completed unit: {self.last_completed}")
        if self.detail:
            parts.append(f"Detail: {self.detail}")
        return sanitize_diagnostics("\n".join(parts), secrets)
