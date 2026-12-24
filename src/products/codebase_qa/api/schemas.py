"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.codebase_qa.domain.projects import ProjectStatus, QuestionStatus


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ChangesOut(Out):
    added: int
    changed: int
    deleted: int
    unchanged: int


class ProjectOut(Out):
    id: UUID
    name: str
    status: ProjectStatus
    version: int = Field(description="Send this back when you upload the project again")
    error: str | None
    files: int
    pieces: int = Field(description="Functions, methods, classes, headings and other parts")
    embedded: int = Field(description="Pieces that can be found by meaning. The others are found by words and names")
    skipped: int = Field(description="Files that are not source code, are too large, or look private")
    redacted: int = Field(description="Likely credentials that were removed before saving")
    changes: ChangesOut = Field(description="Files in the newest upload, compared with the one before")
    updated_by: str
    updated_at: datetime


class SymbolOut(Out):
    id: UUID
    path: str
    kind: str
    name: str
    start: int
    end: int
    signature: str
    doc: str


class SymbolDetailOut(Out):
    symbol: SymbolOut
    callers: list[SymbolOut]
    callees: list[SymbolOut]


class LinesOut(BaseModel):
    path: str
    start: int
    total: int
    lines: list[str]


class QuestionIn(BaseModel):
    text: Text = Field(min_length=3, max_length=2000)
    explain: bool = Field(default=False, description="Also send the code that was found to the AI for an answer")


class HitOut(SymbolOut):
    score: float
    found_by: list[str]
    stale: bool = Field(description="The file has changed or is gone since the question was answered")


class CitationOut(BaseModel):
    path: str
    start: int
    end: int
    quote: str
    stale: bool


class RejectedOut(BaseModel):
    source: str
    quote: str
    reason: str


class ClaimOut(BaseModel):
    text: str
    verified: bool = Field(description="Every quote was found in the code")
    citations: list[CitationOut]
    rejected: list[RejectedOut]


class AnswerOut(BaseModel):
    answerable: bool
    claims: list[ClaimOut]
    gap: str = Field(description="What the code that was found does not show")


class ResultOut(BaseModel):
    hits: list[HitOut] = []
    notice: str | None = None
    answer: AnswerOut | None = None


class QuestionInfoOut(Out):
    id: UUID
    text: str
    explain: bool
    status: QuestionStatus
    asked_by: str
    created_at: datetime


class QuestionOut(QuestionInfoOut):
    result: ResultOut
    error: str | None = Field(description="Why there is no AI answer")
