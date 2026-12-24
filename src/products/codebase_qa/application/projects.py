"""Uploading, replacing and reading projects."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from foundation.domain.errors import Conflict, LimitReached, NotFound
from foundation.domain.plans import PLANS
from foundation.domain.redaction import redact
from products.codebase_qa.domain.archive import read_archive
from products.codebase_qa.domain.projects import Project, Symbol, Upload

from .ports import CodeUnit, CodeUnits

INDEX_JOB = "codebase_qa.index"
STORAGE_ITEM = 2000  # Characters of source code that come with each piece of code in a plan.
UNPACK_AT_ONCE = 2  # Each upload can take 20 MB of memory.
NO_PROJECT = "There is no such project."


@dataclass(frozen=True)
class SymbolDetail:
    symbol: Symbol
    callers: Sequence[Symbol]
    callees: Sequence[Symbol]


class Projects:
    def __init__(self, units: CodeUnits):
        self._units, self._unpacking = units, asyncio.Semaphore(UNPACK_AT_ONCE)

    async def add(self, org_id: UUID, name: str, data: bytes, actor: str) -> Project:
        return await self.add_upload(org_id, name, await self._read(data), actor)

    async def add_upload(self, org_id: UUID, name: str, upload: Upload, actor: str) -> Project:
        async with self._units(org_id) as unit:
            await _check_space(unit, upload)
            name = redact(name.strip())[0][:200] or "Untitled project"
            project_id = await unit.store.add_project(name, actor)
            await _save(unit, org_id, project_id, 1, upload)
        return await self.get(org_id, project_id)

    async def replace(self, org_id: UUID, project_id: UUID, version: int, data: bytes, actor: str) -> Project:
        await self.get(org_id, project_id)
        upload = await self._read(data)
        async with self._units(org_id) as unit:
            await _check_space(unit, upload, project_id)
            started = await unit.store.start_upload(project_id, version, actor)
            if started is None:
                raise Conflict("Someone else uploaded this project meanwhile. Open it again to see the new version.")
            await _save(unit, org_id, project_id, started, upload)
        return await self.get(org_id, project_id)

    async def get(self, org_id: UUID, project_id: UUID) -> Project:
        async with self._units(org_id) as unit:
            project = await unit.store.project(project_id)
        if project is None:
            raise NotFound(NO_PROJECT)
        return project

    async def page(self, org_id: UUID, before: UUID | None, limit: int) -> list[Project]:
        async with self._units(org_id) as unit:
            return await unit.store.projects(before, limit)

    async def delete(self, org_id: UUID, project_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_project(project_id):
                raise NotFound(NO_PROJECT)

    async def lines(self, org_id: UUID, project_id: UUID, path: str) -> list[str]:
        """Only files of the newest upload can be read."""
        async with self._units(org_id) as unit:
            text = await unit.store.file_text(project_id, path)
        if text is None:
            raise NotFound("This file is not in the project's newest upload.")
        return text.split("\n")

    async def symbols(
        self, org_id: UUID, project_id: UUID, text: str, after: UUID | None, limit: int
    ) -> list[Symbol]:
        await self.get(org_id, project_id)
        async with self._units(org_id) as unit:
            return await unit.store.symbols(project_id, text.strip(), after, limit)

    async def symbol(self, org_id: UUID, project_id: UUID, symbol_id: UUID) -> SymbolDetail:
        """Callers and callees are matched by name, so definitions that share a name are mixed."""
        async with self._units(org_id) as unit:
            found = await unit.store.symbol(project_id, symbol_id)
            if found is None:
                raise NotFound("There is no such definition. The project may have been uploaded again.")
            symbol, calls = found
            callers = await unit.store.callers(project_id, symbol_id, symbol.name.rsplit(".", 1)[-1])
            return SymbolDetail(symbol, callers, await unit.store.definitions(project_id, symbol_id, calls))

    async def _read(self, data: bytes) -> Upload:
        """Not in a job, because a job could only read credentials that were saved."""
        async with self._unpacking:
            return await asyncio.to_thread(read_archive, data)


async def _check_space(unit: CodeUnit, upload: Upload, project_id: UUID | None = None) -> None:
    await unit.store.lock_storage()
    limit = PLANS[await unit.store.plan()].storage_items * STORAGE_ITEM
    if await unit.store.characters(except_project=project_id) + upload.characters > limit:
        raise LimitReached(f"Your plan includes {limit // 1_000_000} MB of source code. Remove a project or upgrade.")


async def _save(unit: CodeUnit, org_id: UUID, project_id: UUID, version: int, upload: Upload) -> None:
    changes = await unit.store.replace_files(project_id, upload)
    await unit.store.save_upload(project_id, upload, changes)
    await unit.jobs.add(INDEX_JOB, {"project_id": str(project_id), "version": version}, org_id)
