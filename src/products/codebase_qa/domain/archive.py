"""Chooses the source files of an uploaded zip. What is not source code is not unpacked at all."""

from __future__ import annotations

import fnmatch
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from foundation.domain.errors import InvalidInput
from foundation.domain.source_zip import MAX_ENTRIES, open_source_zip

from .projects import SourceFile, Upload
from .redaction import clean_source

LANGUAGES = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php",
    ".cs": "csharp", ".c": "c", ".h": "c", ".cpp": "cpp", ".swift": "swift", ".sh": "shell", ".sql": "sql",
    ".md": "markdown", ".rst": "text", ".toml": "config", ".yaml": "config", ".yml": "config", ".css": "css",
    ".html": "html",
}
SKIPPED_FOLDERS = {
    "node_modules", "vendor", "dist", "build", "target", "__pycache__", "__macosx", "venv", "env", "site-packages",
    "coverage", "bower_components",
}
SECRET_NAMES = ("*secret*", "*credential*", "*.pem", "*.key", "id_rsa*", "*.min.js", "*.min.css", "*.lock")
MAX_PATTERNS = 200


def read_archive(data: bytes) -> Upload:
    with open_source_zip(data, MAX_ENTRIES) as source:
        ignored = _ignore_rules(source.read(".gitignore"))
        contents = source.read_all(p for p in source.entries if _is_source(p) and not _is_ignored(p, ignored))
        skipped = source.file_count - len(contents)
    return prepare(contents, skipped)


def prepare(contents: Mapping[str, bytes], skipped: int = 0) -> Upload:
    """Text files only, without credentials."""
    files, redacted = [], 0
    for path, content in sorted(contents.items()):
        if b"\0" in content:
            skipped += 1
            continue
        language = LANGUAGES[PurePosixPath(path).suffix.lower()]
        text = content.decode("utf-8-sig", "replace").replace("\r\n", "\n").replace("\r", "\n")
        text, found = clean_source(text, language)
        redacted += found
        files.append(SourceFile(path, language, hashlib.sha256(text.encode()).hexdigest(), text))
    if not files:
        raise InvalidInput("No source files that this product can read were found in the zip.")
    return Upload(files, skipped, redacted)


def _is_source(path: str) -> bool:
    *folders, name = path.split("/")
    if name.startswith(".") or any(f.startswith(".") or f.lower() in SKIPPED_FOLDERS for f in folders):
        return False
    lower = name.lower()
    suffix = PurePosixPath(lower).suffix
    secret = suffix != ".py" and any(fnmatch.fnmatchcase(lower, p) for p in SECRET_NAMES)
    return suffix in LANGUAGES and not secret


@dataclass(frozen=True)
class _Ignored:
    names: re.Pattern[str] | None  # Patterns without a slash: any file or folder with this name.
    paths: re.Pattern[str] | None  # Patterns with a slash: counted from the top folder.


def _ignore_rules(content: bytes | None) -> _Ignored:
    """Simple patterns from the top-level .gitignore. Negations and nested files are not supported."""
    lines = [line.strip() for line in (content or b"").decode("utf-8", "replace").splitlines()]
    patterns = [line.rstrip("/") for line in lines if line and line[0] not in "#!" and len(line) <= 200]
    patterns = [p.removeprefix("**/") for p in patterns if p][:MAX_PATTERNS]
    return _Ignored(
        _any_of([p for p in patterns if "/" not in p]), _any_of([p.lstrip("/") for p in patterns if "/" in p])
    )


def _any_of(patterns: list[str]) -> re.Pattern[str] | None:
    return re.compile("|".join(map(fnmatch.translate, patterns))) if patterns else None


def _is_ignored(path: str, ignored: _Ignored) -> bool:
    parts = path.split("/")
    return any(
        (ignored.names and ignored.names.match(part))
        or (ignored.paths and ignored.paths.match("/".join(parts[: i + 1])))
        for i, part in enumerate(parts)
    )
