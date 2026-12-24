"""Removes credentials from source code. In other files than code, every value of a secret is removed."""

from __future__ import annotations

from foundation.domain.redaction import CODE_RULES, RULES, redact

PLAIN_LANGUAGES = {"config", "shell", "markdown", "text"}


def clean_source(text: str, language: str) -> tuple[str, int]:
    return redact(text, RULES if language in PLAIN_LANGUAGES else CODE_RULES)
