"""Projects, files, pieces and questions in Postgres. Row-level security limits every query to one organization;
queries also name `org_id`, so they use the right index and stay correct on their own."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from pgvector import Vector
from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.codebase_qa.application.ports import NewPiece, StoredPiece
from products.codebase_qa.domain.projects import (
    Changes,
    Hit,
    Piece,
    Project,
    ProjectStatus,
    Question,
    QuestionInfo,
    QuestionStatus,
    SourceFile,
    Symbol,
    Upload,
)
from products.codebase_qa.domain.search import WordMatch

PROJECT = """id, name, status, version, error, files, pieces, embedded, skipped, redacted, changes, updated_by,
    updated_at"""
SYMBOL = "p.id, f.path, p.kind, p.name, p.first_line AS start, p.last_line AS end, p.signature, p.doc"
JOINED = "codebase_qa_pieces p JOIN codebase_qa_files f ON f.id = p.file_id"
INSIDE = "p.org_id = %(org)s AND p.project_id = %(project)s"
DEFINED = "p.kind IN ('function', 'method', 'class')"
QUESTION = "id, text, explain, status, asked_by, created_at"
MAX_QUESTIONS = 200
NEIGHBOURS = 50


class PostgresCode(OrganizationStore):
    async def lock_storage(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('codebase_qa:' || %(org)s::text, 0))")

    async def characters(self, except_project: UUID | None = None) -> int:
        row = await self._one(
            """SELECT coalesce(sum(characters), 0)::bigint AS n FROM codebase_qa_projects
               WHERE org_id = %(org)s AND id IS DISTINCT FROM %(project)s::uuid""",
            project=except_project,
        )
        return row["n"] if row else 0

    async def piece_count(self) -> int:
        row = await self._one("SELECT count(*) AS n FROM codebase_qa_pieces WHERE org_id = %(org)s")
        return row["n"] if row else 0

    # Projects

    async def add_project(self, name: str, actor: str) -> UUID:
        row = await self._one(
            """INSERT INTO codebase_qa_projects (org_id, name, updated_by) VALUES (%(org)s, %(name)s, %(actor)s)
               RETURNING id""",
            name=name, actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def start_upload(self, project_id: UUID, version: int, actor: str) -> int | None:
        row = await self._one(
            """UPDATE codebase_qa_projects SET version = version + 1, status = 'indexing', error = NULL,
               updated_by = %(actor)s, updated_at = now()
               WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s RETURNING version""",
            id=project_id, version=version, actor=actor,
        )
        return row["version"] if row else None

    async def replace_files(self, project_id: UUID, upload: Upload) -> Changes:
        rows = await self._all(
            "SELECT path, digest FROM codebase_qa_files WHERE org_id = %(org)s AND project_id = %(id)s", id=project_id
        )
        before, after = {r["path"]: r["digest"] for r in rows}, {f.path: f.digest for f in upload.files}
        gone = [path for path, digest in before.items() if after.get(path) != digest]
        new = [f for f in upload.files if before.get(f.path) != f.digest]
        await self._changed(
            """DELETE FROM codebase_qa_files WHERE org_id = %(org)s AND project_id = %(id)s
               AND path = ANY(%(paths)s::text[])""",
            id=project_id, paths=gone,
        )
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO codebase_qa_files (org_id, project_id, path, language, digest, content)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [(self._org, project_id, f.path, f.language, f.digest, f.text) for f in new],
            )
        added = sum(f.path not in before for f in new)
        deleted = sum(path not in after for path in gone)
        return Changes(added, len(new) - added, deleted, len(upload.files) - len(new))

    async def save_upload(self, project_id: UUID, upload: Upload, changes: Changes) -> None:
        await self._changed(
            """UPDATE codebase_qa_projects SET files = %(files)s, characters = %(characters)s, skipped = %(skipped)s,
               redacted = %(redacted)s, changes = %(changes)s WHERE org_id = %(org)s AND id = %(id)s""",
            id=project_id, files=len(upload.files), characters=upload.characters, skipped=upload.skipped,
            redacted=upload.redacted, changes=Jsonb(asdict(changes)),
        )

    async def project(self, project_id: UUID) -> Project | None:
        row = await self._one(
            f"SELECT {PROJECT} FROM codebase_qa_projects WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=project_id,
        )
        return _project(row) if row else None

    async def projects(self, before: UUID | None, limit: int) -> list[Project]:
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {PROJECT} FROM codebase_qa_projects WHERE org_id = %(org)s{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [_project(r) for r in rows]

    async def delete_project(self, project_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM codebase_qa_projects WHERE org_id = %(org)s AND id = %(id)s", id=project_id
        )

    # Indexing

    async def is_indexing(self, project_id: UUID, version: int) -> bool:
        row = await self._one(
            """SELECT id FROM codebase_qa_projects WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s
               AND status = 'indexing' FOR UPDATE""",
            id=project_id, version=version,
        )
        return row is not None

    async def files_to_cut(self, project_id: UUID, limit: int) -> list[tuple[UUID, SourceFile]]:
        rows = await self._all(
            """SELECT id, path, language, digest, content AS text FROM codebase_qa_files
               WHERE org_id = %(org)s AND project_id = %(project)s AND NOT cut ORDER BY id LIMIT %(limit)s""",
            project=project_id, limit=limit,
        )
        return [(r.pop("id"), SourceFile(**r)) for r in rows]

    async def save_pieces(self, project_id: UUID, files: Sequence[UUID], pieces: Sequence[NewPiece]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO codebase_qa_pieces (org_id, project_id, file_id, kind, name, short_name, first_line,
                     last_line, signature, doc, content, calls, terms, weights, length)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (self._org, project_id, n.file_id, p.kind, p.name, p.short_name, p.start, p.end, p.signature,
                     p.doc, p.text, list(p.calls), list(n.words.weights), list(n.words.weights.values()),
                     n.words.length)
                    for n in pieces if (p := n.piece)
                ],
            )
        await self._changed(
            "UPDATE codebase_qa_files SET cut = true WHERE org_id = %(org)s AND id = ANY(%(files)s)", files=list(files)
        )

    async def finish_indexing(self, project_id: UUID, version: int, error: str | None = None) -> bool:
        return await self._changed(
            """UPDATE codebase_qa_projects j SET status = %(status)s, error = %(error)s, pieces = n.pieces,
               embedded = n.embedded, average_length = n.average
               FROM (SELECT count(*) AS pieces, count(embedding) AS embedded, coalesce(avg(length), 0) AS average
                     FROM codebase_qa_pieces WHERE org_id = %(org)s AND project_id = %(id)s) n
               WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s AND status = 'indexing'""",
            id=project_id, version=version, error=error, status="failed" if error else "ready",
        )

    async def pieces_to_embed(self, project_id: UUID, limit: int) -> list[StoredPiece]:
        rows = await self._all(
            f"""SELECT {SYMBOL}, p.content AS text FROM {JOINED} WHERE {INSIDE} AND p.embedding IS NULL
                ORDER BY p.id LIMIT %(limit)s""",  # noqa: S608
            project=project_id, limit=limit,
        )
        return [StoredPiece(r.pop("id"), r.pop("path"), Piece(**r)) for r in rows]

    async def save_embeddings(self, project_id: UUID, embeddings: Mapping[UUID, list[float]]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                "UPDATE codebase_qa_pieces SET embedding = %s WHERE org_id = %s AND id = %s",
                [(Vector(v), self._org, key) for key, v in embeddings.items()],
            )
        await self._changed(
            """UPDATE codebase_qa_projects SET embedded = (SELECT count(embedding) FROM codebase_qa_pieces
                 WHERE org_id = %(org)s AND project_id = %(id)s) WHERE org_id = %(org)s AND id = %(id)s""",
            id=project_id,
        )

    # Reading and searching. Plans limit pieces per organization, so an exact scan of one project is fast.

    async def file_text(self, project_id: UUID, path: str) -> str | None:
        row = await self._one(
            """SELECT content FROM codebase_qa_files WHERE org_id = %(org)s AND project_id = %(project)s
               AND path = %(path)s""",
            project=project_id, path=path,
        )
        return row["content"] if row else None

    async def digests(self, project_id: UUID, paths: Collection[str]) -> dict[str, str]:
        rows = await self._all(
            """SELECT path, digest FROM codebase_qa_files WHERE org_id = %(org)s AND project_id = %(project)s
               AND path = ANY(%(paths)s::text[])""",
            project=project_id, paths=list(paths),
        )
        return {r["path"]: r["digest"] for r in rows}

    async def symbols(self, project_id: UUID, text: str, after: UUID | None, limit: int) -> list[Symbol]:
        later = " AND p.id > %(after)s" if after else ""
        rows = await self._all(
            f"""SELECT {SYMBOL} FROM {JOINED} WHERE {INSIDE} AND {DEFINED}
                AND strpos(lower(p.name), lower(%(text)s)) > 0{later} ORDER BY p.id LIMIT %(limit)s""",  # noqa: S608
            project=project_id, text=text, after=after, limit=limit,
        )
        return [Symbol(**r) for r in rows]

    async def symbol(self, project_id: UUID, symbol_id: UUID) -> tuple[Symbol, list[str]] | None:
        row = await self._one(
            f"SELECT {SYMBOL}, p.calls FROM {JOINED} WHERE {INSIDE} AND {DEFINED} AND p.id = %(id)s",  # noqa: S608
            project=project_id, id=symbol_id,
        )
        if row is None:
            return None
        calls = row.pop("calls")
        return Symbol(**row), calls

    async def callers(self, project_id: UUID, symbol_id: UUID, name: str) -> list[Symbol]:
        rows = await self._all(
            f"""SELECT {SYMBOL} FROM {JOINED} WHERE {INSIDE} AND p.calls @> ARRAY[%(name)s::text] AND p.id <> %(id)s
                ORDER BY f.path, p.first_line LIMIT {NEIGHBOURS}""",  # noqa: S608
            project=project_id, id=symbol_id, name=name,
        )
        return [Symbol(**r) for r in rows]

    async def definitions(self, project_id: UUID, symbol_id: UUID, names: Sequence[str]) -> list[Symbol]:
        rows = await self._all(
            f"""SELECT {SYMBOL} FROM {JOINED} WHERE {INSIDE} AND {DEFINED} AND p.short_name = ANY(%(names)s::text[])
                AND p.id <> %(id)s ORDER BY f.path, p.first_line LIMIT {NEIGHBOURS}""",  # noqa: S608
            project=project_id, id=symbol_id, names=list(names),
        )
        return [Symbol(**r) for r in rows]

    async def average_length(self, project_id: UUID) -> float:
        row = await self._one(
            "SELECT average_length FROM codebase_qa_projects WHERE org_id = %(org)s AND id = %(id)s", id=project_id
        )
        return row["average_length"] if row else 0

    async def word_matches(self, project_id: UUID, words: Sequence[str]) -> list[WordMatch[UUID]]:
        rows = await self._all(
            f"""SELECT p.id, p.length, (SELECT jsonb_object_agg(u.term, u.weight)
                  FROM unnest(p.terms, p.weights) u (term, weight) WHERE u.term = ANY(%(words)s::text[])) AS found
                FROM codebase_qa_pieces p WHERE {INSIDE} AND p.terms && %(words)s::text[]""",  # noqa: S608
            project=project_id, words=list(words),
        )
        return [WordMatch(r["id"], r["length"], r["found"]) for r in rows]

    async def named(self, project_id: UUID, names: Sequence[str], limit: int) -> list[UUID]:
        rows = await self._all(
            f"""SELECT p.id FROM codebase_qa_pieces p WHERE {INSIDE} AND {DEFINED}
                AND p.short_name = ANY(%(shorts)s::text[])
                ORDER BY p.name = ANY(%(names)s::text[]) DESC, p.id LIMIT %(limit)s""",  # noqa: S608
            project=project_id, names=list(names), shorts=[n.rsplit(".", 1)[-1] for n in names], limit=limit,
        )
        return [r["id"] for r in rows]

    async def nearest(self, project_id: UUID, embedding: list[float], limit: int) -> list[UUID]:
        rows = await self._all(
            f"""SELECT p.id FROM codebase_qa_pieces p WHERE {INSIDE} AND p.embedding IS NOT NULL
                ORDER BY p.embedding <=> %(vector)s LIMIT %(limit)s""",  # noqa: S608
            project=project_id, vector=Vector(embedding), limit=limit,
        )
        return [r["id"] for r in rows]

    async def hits(self, project_id: UUID, ids: Collection[UUID]) -> dict[UUID, Hit]:
        rows = await self._all(
            f"""SELECT {SYMBOL}, p.content AS text, f.digest FROM {JOINED}
                WHERE {INSIDE} AND p.id = ANY(%(ids)s)""",  # noqa: S608
            project=project_id, ids=list(ids),
        )
        return {r["id"]: Hit(**r) for r in rows}

    # Questions

    async def add_question(self, project_id: UUID, text: str, explain: bool, actor: str) -> UUID:
        await self._changed(
            f"""DELETE FROM codebase_qa_questions WHERE org_id = %(org)s AND id IN (
                  SELECT id FROM codebase_qa_questions WHERE org_id = %(org)s AND project_id = %(project)s
                  ORDER BY id DESC OFFSET {MAX_QUESTIONS - 1})""",  # noqa: S608
            project=project_id,
        )
        row = await self._one(
            """INSERT INTO codebase_qa_questions (org_id, project_id, text, explain, asked_by)
               VALUES (%(org)s, %(project)s, %(text)s, %(explain)s, %(actor)s) RETURNING id""",
            project=project_id, text=text, explain=explain, actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def question(self, project_id: UUID, question_id: UUID) -> Question | None:
        row = await self._one(
            f"""SELECT {QUESTION}, project_id, result, error FROM codebase_qa_questions
                WHERE org_id = %(org)s AND project_id = %(project)s AND id = %(id)s""",  # noqa: S608
            project=project_id, id=question_id,
        )
        return Question(**_question(row)) if row else None

    async def questions(self, project_id: UUID, before: UUID | None, limit: int) -> list[QuestionInfo]:
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {QUESTION} FROM codebase_qa_questions WHERE org_id = %(org)s AND project_id = %(project)s{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            project=project_id, before=before, limit=limit,
        )
        return [QuestionInfo(**_question(r)) for r in rows]

    async def save_answer(self, question_id: UUID, result: Mapping[str, Any], error: str | None) -> bool:
        return await self._changed(
            """UPDATE codebase_qa_questions SET status = 'ready', result = %(result)s, error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=question_id, result=Jsonb(dict(result)), error=error,
        )

    async def fail_question(self, question_id: UUID, error: str) -> bool:
        return await self._changed(
            """UPDATE codebase_qa_questions SET status = 'failed', error = %(error)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=question_id, error=error,
        )

    async def delete_question(self, project_id: UUID, question_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM codebase_qa_questions WHERE org_id = %(org)s AND project_id = %(project)s AND id = %(id)s",
            project=project_id, id=question_id,
        )


def _project(row: Row) -> Project:
    values: Row = row | {"status": ProjectStatus(row["status"]), "changes": Changes(**row["changes"])}
    return Project(**values)


def _question(row: Row) -> Row:
    return row | {"status": QuestionStatus(row["status"])}


@dataclass(frozen=True)
class CodeSession:
    store: PostgresCode
    jobs: PostgresJobs


class PostgresCodeUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[CodeSession]:
        async with self._database.transaction(org_id) as connection:
            yield CodeSession(PostgresCode(connection, org_id), PostgresJobs(connection))
