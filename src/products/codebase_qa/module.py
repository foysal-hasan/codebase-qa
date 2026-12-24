"""Connects the parts of codebase QA and hands them to the service."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.indexing import EMBED_JOB, Indexing
from .application.projects import INDEX_JOB, Projects
from .application.questions import ANSWER_JOB, PRODUCT, Questions
from .domain.archive import prepare
from .domain.projects import Upload
from .infrastructure.store import PostgresCodeUnits

SAMPLE = Path(__file__).parent / "data" / "sample_shop.json"


def load_sample() -> Upload:
    files = json.loads(SAMPLE.read_text(encoding="utf-8"))
    return prepare({path: text.encode() for path, text in files.items()})


def create(services: Services) -> ProductModule:
    units = PostgresCodeUnits(services.database)
    indexing = Indexing(units, services.embedder)
    questions = Questions(units, services.embedder, services.model)

    async def index(job: Job) -> None:
        await indexing.index(*_project(job), job.payload["version"])

    async def index_failed(job: Job) -> None:
        await indexing.give_up(*_project(job), job.payload["version"])

    async def embed(job: Job) -> None:
        await indexing.embed(*_project(job), job.payload["version"])

    async def answer(job: Job) -> None:
        await questions.answer(*_project(job), UUID(job.payload["question_id"]))

    async def answer_failed(job: Job) -> None:
        org_id, _ = _project(job)
        await questions.give_up(org_id, UUID(job.payload["question_id"]))

    return ProductModule(
        slug=PRODUCT,
        name="Codebase QA",
        summary="Ask questions about your code and get answers that quote it by file and line.",
        router=build_router(Projects(units), questions, load_sample()),
        jobs={INDEX_JOB: index, EMBED_JOB: embed, ANSWER_JOB: answer},
        failed_jobs={INDEX_JOB: index_failed, ANSWER_JOB: answer_failed},
    )


def _project(job: Job) -> tuple[UUID, UUID]:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id, UUID(job.payload["project_id"])
