"""The secrets' redaction (worker R19): `redact`, used by the router's call, and the worker's `Redactor`, built once
from its configuration and passed wherever the worker redacts."""

from __future__ import annotations

import builtins
from pathlib import Path


def redact(text: str, secrets: tuple[str, ...]) -> str:
    """Each secret replaced by `***` (R19). Redact before cutting a text: a cut through a secret leaves a part that no
    longer matches."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, '***')
    return text


class Redactor:
    """R19's secrets, the non-empty ones, each once, each replaced by `***` in a text, in bytes or in a file. The
    longest come first, so that a secret containing another is replaced whole."""

    def __init__(self, secrets: tuple[str, ...]) -> None:
        self.secrets = tuple(sorted(dict.fromkeys(secret for secret in secrets if secret), key=len, reverse=True))
        self._encoded = tuple(secret.encode() for secret in self.secrets)

    def text(self, text: str) -> str:
        return redact(text, self.secrets)

    def bytes(self, data: builtins.bytes) -> builtins.bytes:
        """Each secret's UTF-8 encoding replaced by `***`, in the secrets' order."""
        for secret in self._encoded:
            data = data.replace(secret, b'***')
        return data

    def file(self, path: Path) -> None:
        """D33: the file redacted in place. A UTF-8 round trip with `surrogateescape` is byte-exact for any file, so
        every byte but the secrets' stays; the file is written only when it changed. An OSError of the read or the
        write propagates."""
        raw = path.read_bytes()
        redacted = self.text(raw.decode('utf-8', errors='surrogateescape')).encode('utf-8', errors='surrogateescape')
        if redacted != raw:
            path.write_bytes(redacted)
