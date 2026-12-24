"""A project is the newest upload of one codebase, cut into pieces, with the questions asked about it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID


class ProjectStatus(StrEnum):
    INDEXING = "indexing"
    READY = "ready"
    FAILED = "failed"


class QuestionStatus(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class SourceFile:
    path: str
    language: str
    digest: str
    text: str


@dataclass(frozen=True)
class Upload:
    files: Sequence[SourceFile]
    skipped: int  # Files that are not source code, or should not be read.
    redacted: int

    @property
    def characters(self) -> int:
        return sum(len(f.text) for f in self.files)


@dataclass(frozen=True)
class Piece:
    """Lines `start` to `end` of a file. `text` holds those lines, cut when they are very long."""

    kind: str  # function, method, class, module, section or window
    name: str
    start: int
    end: int
    signature: str
    doc: str
    text: str
    calls: Sequence[str] = field(default_factory=list)

    @property
    def short_name(self) -> str:
        return self.name.rsplit(".", 1)[-1]


@dataclass(frozen=True)
class Changes:
    added: int
    changed: int
    deleted: int
    unchanged: int


@dataclass(frozen=True)
class Project:
    id: UUID
    name: str
    status: ProjectStatus
    version: int
    error: str | None
    files: int
    pieces: int
    embedded: int
    skipped: int
    redacted: int
    changes: Changes
    updated_by: str
    updated_at: datetime


@dataclass(frozen=True)
class Symbol:
    id: UUID
    path: str
    kind: str
    name: str
    start: int
    end: int
    signature: str
    doc: str


@dataclass(frozen=True)
class Hit(Symbol):
    text: str
    digest: str


@dataclass(frozen=True)
class QuestionInfo:
    id: UUID
    text: str
    explain: bool
    status: QuestionStatus
    asked_by: str
    created_at: datetime


@dataclass(frozen=True)
class Question(QuestionInfo):
    project_id: UUID
    result: Mapping[str, Any]
    error: str | None
