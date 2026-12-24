"""Background jobs that cut new files into pieces and compute their embeddings. Work is saved in batches,
so a job that stops halfway goes on where it was."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.plans import PLANS
from products.codebase_qa.domain.chunker import cut
from products.codebase_qa.domain.projects import SourceFile
from products.codebase_qa.domain.search import embedding_text, weigh

from .ports import CodeUnits, NewPiece

EMBED_JOB = "codebase_qa.embed"
FILES_AT_ONCE = 50
PIECES_AT_ONCE = 200


class Indexing:
    def __init__(self, units: CodeUnits, embedder: Embedder):
        self._units, self._embedder = units, embedder

    async def index(self, org_id: UUID, project_id: UUID, version: int) -> None:
        while await self._cut_batch(org_id, project_id, version):
            pass

    async def _cut_batch(self, org_id: UUID, project_id: UUID, version: int) -> bool:
        """Whether there may be more to do."""
        async with self._units(org_id) as unit:
            files = await unit.store.files_to_cut(project_id, FILES_AT_ONCE)
        pieces = await asyncio.to_thread(_cut_all, files)
        async with self._units(org_id) as unit:
            await unit.store.lock_storage()
            if not await unit.store.is_indexing(project_id, version):
                return False
            if not files:
                await unit.store.finish_indexing(project_id, version)
                await unit.jobs.add(EMBED_JOB, {"project_id": str(project_id), "version": version}, org_id)
                return False
            limit = PLANS[await unit.store.plan()].storage_items
            if await unit.store.piece_count() + len(pieces) > limit:
                error = f"Your plan includes {limit:,} pieces of code, such as functions. Remove a project or upgrade."
                await unit.store.finish_indexing(project_id, version, error)
                return False
            await unit.store.save_pieces(project_id, [file_id for file_id, _ in files], pieces)
        return True

    async def give_up(self, org_id: UUID, project_id: UUID, version: int) -> None:
        async with self._units(org_id) as unit:
            error = "The app failed while reading this project. Upload the code again."
            await unit.store.finish_indexing(project_id, version, error)

    async def embed(self, org_id: UUID, project_id: UUID, version: int) -> None:
        """One batch. The next one is a new job, so a large project does not run into the time limit of a job."""
        async with self._units(org_id) as unit:
            project = await unit.store.project(project_id)
            if project is None or project.version != version:
                return
            waiting = await unit.store.pieces_to_embed(project_id, PIECES_AT_ONCE)
        if not waiting:
            return
        vectors = await self._embedder.embed([embedding_text(p.path, p.piece) for p in waiting])
        async with self._units(org_id) as unit:
            embeddings = {p.id: v for p, v in zip(waiting, vectors, strict=True)}
            await unit.store.save_embeddings(project_id, embeddings)
            await unit.jobs.add(EMBED_JOB, {"project_id": str(project_id), "version": version}, org_id)


def _cut_all(files: Sequence[tuple[UUID, SourceFile]]) -> list[NewPiece]:
    return [NewPiece(file_id, piece, weigh(file.path, piece)) for file_id, file in files for piece in cut(file)]
