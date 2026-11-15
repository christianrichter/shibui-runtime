"""The secrets' redaction (worker R19), shared by the worker, the router's call and the orchestrator's workspace pin."""

from __future__ import annotations


def redact(text: str, secrets: tuple[str, ...]) -> str:
    """Each secret replaced by `***` (R19). Redact before cutting a text: a cut through a secret leaves a part that no
    longer matches."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, '***')
    return text
