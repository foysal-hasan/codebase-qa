"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, UploadFile

from foundation.api.dependencies import PrincipalDep
from products.codebase_qa.application.projects import Projects
from products.codebase_qa.application.questions import Questions
from products.codebase_qa.domain.projects import Upload

from .schemas import (
    LinesOut,
    ProjectOut,
    QuestionIn,
    QuestionInfoOut,
    QuestionOut,
    SymbolDetailOut,
    SymbolOut,
    Text,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return items older than this id")]
Zip = Annotated[UploadFile, File(description="A zip of the source code, up to 5 MB")]
SHOWN = 2000


def build_router(projects: Projects, questions: Questions, sample: Upload) -> APIRouter:
    router = APIRouter(tags=["Codebase QA"])

    @router.post("/projects", status_code=202)
    async def add_project(
        file: Zip, who: PrincipalDep, name: Annotated[Text, Form(max_length=200)] = ""
    ) -> ProjectOut:
        """Your code is read, never run. Read the project until its status is no longer `indexing`."""
        name = name.strip() or (file.filename or "").removesuffix(".zip")
        return ProjectOut.model_validate(await projects.add(who.org_id, name, await file.read(), who.actor))

    @router.post("/projects/sample", status_code=202)
    async def add_sample(who: PrincipalDep) -> ProjectOut:
        """The code of an invented shop, to try the product with."""
        return ProjectOut.model_validate(await projects.add_upload(who.org_id, "Sample shop", sample, who.actor))

    @router.get("/projects")
    async def list_projects(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[ProjectOut]:
        """Your organization's projects, newest first."""
        return [ProjectOut.model_validate(p) for p in await projects.page(who.org_id, before, limit)]

    @router.get("/projects/{project_id}")
    async def get_project(project_id: UUID, who: PrincipalDep) -> ProjectOut:
        """One project: whether it is ready, its size, and what changed in the newest upload."""
        return ProjectOut.model_validate(await projects.get(who.org_id, project_id))

    @router.put("/projects/{project_id}/code", status_code=202)
    async def replace_code(
        project_id: UUID, file: Zip, version: Annotated[int, Form(ge=1, le=2**31 - 1)], who: PrincipalDep
    ) -> ProjectOut:
        """Replaces all code. Files that did not change are not read again."""
        data = await file.read()
        return ProjectOut.model_validate(await projects.replace(who.org_id, project_id, version, data, who.actor))

    @router.delete("/projects/{project_id}", status_code=204)
    async def delete_project(project_id: UUID, who: PrincipalDep) -> None:
        """Deletes the project with its code, its questions and their answers."""
        await projects.delete(who.org_id, project_id)

    @router.get("/projects/{project_id}/lines")
    async def get_lines(
        project_id: UUID, path: Annotated[Text, Query(max_length=1000)], who: PrincipalDep,
        start: Annotated[int, Query(ge=1, le=1_000_000)] = 1, count: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> LinesOut:
        """Lines of one file, as they are in the newest upload."""
        lines = await projects.lines(who.org_id, project_id, path)
        shown = [line[:SHOWN] for line in lines[start - 1 : start - 1 + count]]
        return LinesOut(path=path, start=start, total=len(lines), lines=shown)

    @router.get("/projects/{project_id}/symbols")
    async def list_symbols(
        project_id: UUID, who: PrincipalDep, q: Annotated[Text, Query(max_length=200)] = "",
        after: Annotated[UUID | None, Query(description="Return definitions that follow this id")] = None,
        limit: Limit = 50,
    ) -> list[SymbolOut]:
        """Functions, methods and classes with `q` in their name."""
        found = await projects.symbols(who.org_id, project_id, q, after, limit)
        return [SymbolOut.model_validate(s) for s in found]

    @router.get("/projects/{project_id}/symbols/{symbol_id}")
    async def get_symbol(project_id: UUID, symbol_id: UUID, who: PrincipalDep) -> SymbolDetailOut:
        """Who calls it, and what it calls. Matched by name, so definitions that share a name are mixed."""
        return SymbolDetailOut.model_validate(await projects.symbol(who.org_id, project_id, symbol_id))

    @router.post("/projects/{project_id}/questions", status_code=202)
    async def ask(project_id: UUID, body: QuestionIn, who: PrincipalDep) -> QuestionOut:
        """Read the question until its status is no longer `working`. The newest 200 of a project are kept."""
        found = await questions.ask(who.org_id, project_id, body.text, body.explain, who.actor)
        return QuestionOut.model_validate(found)

    @router.get("/projects/{project_id}/questions")
    async def list_questions(
        project_id: UUID, who: PrincipalDep, before: Before = None, limit: Limit = 50
    ) -> list[QuestionInfoOut]:
        """The questions asked about a project, newest first, without their answers."""
        found = await questions.page(who.org_id, project_id, before, limit)
        return [QuestionInfoOut.model_validate(q) for q in found]

    @router.get("/projects/{project_id}/questions/{question_id}")
    async def get_question(project_id: UUID, question_id: UUID, who: PrincipalDep) -> QuestionOut:
        """One question with the code that was found and the AI answer. `stale` marks files that changed since."""
        return QuestionOut.model_validate(await questions.get(who.org_id, project_id, question_id))

    @router.delete("/projects/{project_id}/questions/{question_id}", status_code=204)
    async def delete_question(project_id: UUID, question_id: UUID, who: PrincipalDep) -> None:
        """Deletes one question and its answer."""
        await questions.delete(who.org_id, project_id, question_id)

    return router
