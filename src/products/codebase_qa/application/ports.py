"""Storage the product needs. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.codebase_qa.domain.projects import (
    Changes,
    Hit,
    Piece,
    Project,
    Question,
    QuestionInfo,
    SourceFile,
    Symbol,
    Upload,
)
from products.codebase_qa.domain.search import Weighed, WordMatch


@dataclass(frozen=True)
class NewPiece:
    file_id: UUID
    piece: Piece
    words: Weighed


@dataclass(frozen=True)
class StoredPiece:
    id: UUID
    path: str
    piece: Piece


class CodeStore(Protocol):
    async def plan(self) -> str: ...
    async def lock_storage(self) -> None: ...
    async def characters(self, except_project: UUID | None = None) -> int:
        """The size of all saved source files."""

    async def piece_count(self) -> int: ...

    # Projects
    async def add_project(self, name: str, actor: str) -> UUID: ...
    async def start_upload(self, project_id: UUID, version: int, actor: str) -> int | None:
        """Return the new version, or None if `version` is not the current one."""

    async def replace_files(self, project_id: UUID, upload: Upload) -> Changes:
        """Unchanged files keep their pieces."""

    async def save_upload(self, project_id: UUID, upload: Upload, changes: Changes) -> None: ...
    async def project(self, project_id: UUID) -> Project | None: ...
    async def projects(self, before: UUID | None, limit: int) -> list[Project]: ...
    async def delete_project(self, project_id: UUID) -> bool: ...

    # Indexing
    async def is_indexing(self, project_id: UUID, version: int) -> bool:
        """Whether this version still waits to be indexed. Holds other uploads back until the transaction ends."""

    async def files_to_cut(self, project_id: UUID, limit: int) -> list[tuple[UUID, SourceFile]]: ...
    async def save_pieces(self, project_id: UUID, files: Sequence[UUID], pieces: Sequence[NewPiece]) -> None: ...
    async def finish_indexing(self, project_id: UUID, version: int, error: str | None = None) -> bool:
        """Only if this version still waits to be indexed."""

    async def pieces_to_embed(self, project_id: UUID, limit: int) -> list[StoredPiece]: ...
    async def save_embeddings(self, project_id: UUID, embeddings: Mapping[UUID, list[float]]) -> None: ...

    # Reading and searching
    async def file_text(self, project_id: UUID, path: str) -> str | None: ...
    async def digests(self, project_id: UUID, paths: Collection[str]) -> dict[str, str]: ...
    async def symbols(self, project_id: UUID, text: str, after: UUID | None, limit: int) -> list[Symbol]: ...
    async def symbol(self, project_id: UUID, symbol_id: UUID) -> tuple[Symbol, list[str]] | None:
        """A definition and the names it calls."""

    async def callers(self, project_id: UUID, symbol_id: UUID, name: str) -> list[Symbol]: ...
    async def definitions(self, project_id: UUID, symbol_id: UUID, names: Sequence[str]) -> list[Symbol]: ...
    async def average_length(self, project_id: UUID) -> float: ...
    async def word_matches(self, project_id: UUID, words: Sequence[str]) -> list[WordMatch[UUID]]: ...
    async def named(self, project_id: UUID, names: Sequence[str], limit: int) -> list[UUID]: ...
    async def nearest(self, project_id: UUID, embedding: list[float], limit: int) -> list[UUID]: ...
    async def hits(self, project_id: UUID, ids: Collection[UUID]) -> dict[UUID, Hit]: ...

    # Questions
    async def add_question(self, project_id: UUID, text: str, explain: bool, actor: str) -> UUID:
        """The oldest questions of the project make room for new ones."""

    async def question(self, project_id: UUID, question_id: UUID) -> Question | None: ...
    async def questions(self, project_id: UUID, before: UUID | None, limit: int) -> list[QuestionInfo]: ...
    async def save_answer(self, question_id: UUID, result: Mapping[str, Any], error: str | None) -> bool:
        """Only while the question is being worked on."""

    async def fail_question(self, question_id: UUID, error: str) -> bool:
        """Only while the question is being worked on."""

    async def delete_question(self, project_id: UUID, question_id: UUID) -> bool: ...


class CodeUnit(Protocol):
    @property
    def store(self) -> CodeStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class CodeUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[CodeUnit]: ...
