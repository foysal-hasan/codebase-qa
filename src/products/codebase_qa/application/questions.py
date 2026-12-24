"""Questions about a project. A job searches the code and, when asked to, lets the AI write a checked answer."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any
from uuid import UUID

from foundation.application.ports import Embedder, LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound, Unavailable
from foundation.domain.redaction import redact
from products.codebase_qa.domain.answering import INSTRUCTIONS, Draft, build_prompt, number_sources, verify
from products.codebase_qa.domain.projects import Hit, Project, ProjectStatus, Question, QuestionInfo, QuestionStatus
from products.codebase_qa.domain.search import POOL, Ranked, fuse, named_symbols, question_words, rank_words

from .ports import CodeStore, CodeUnits
from .projects import NO_PROJECT

PRODUCT = "codebase-qa"
ANSWER_JOB = "codebase_qa.answer"
NO_QUESTION = "There is no such question."


class Questions:
    def __init__(self, units: CodeUnits, embedder: Embedder, model: LanguageModel):
        self._units, self._embedder, self._model = units, embedder, model

    async def ask(self, org_id: UUID, project_id: UUID, text: str, explain: bool, actor: str) -> Question:
        text = redact(text.strip())[0]
        if len(text) < 3:
            raise InvalidInput("Write a question first.")
        async with self._units(org_id) as unit:
            project = await unit.store.project(project_id)
            if project is None:
                raise NotFound(NO_PROJECT)
            if project.status is not ProjectStatus.READY:
                raise Conflict("This project is not ready for questions. Wait for the upload, or upload it again.")
            question_id = await unit.store.add_question(project_id, text, explain, actor)
            payload = {"project_id": str(project_id), "question_id": str(question_id)}
            await unit.jobs.add(ANSWER_JOB, payload, org_id)
        return await self.get(org_id, project_id, question_id)

    async def answer(self, org_id: UUID, project_id: UUID, question_id: UUID) -> None:
        async with self._units(org_id) as unit:
            question = await unit.store.question(project_id, question_id)
        if question is None or question.status is not QuestionStatus.WORKING:
            return
        [embedding] = await self._embedder.embed([question.text])
        async with self._units(org_id) as unit:
            project, plan = await unit.store.project(project_id), await unit.store.plan()
            if project is None:
                return
            ranked, hits = await _search(unit.store, project, question.text, embedding)
        result: dict[str, Any] = {
            "hits": [_plain(r, hit) for r, hit in zip(ranked, hits, strict=True)],
            "notice": _notice(project, ranked),
            "answer": None,
        }
        error = None
        if question.explain and hits:
            result["answer"], error = await self._explain(org_id, plan, question.text, hits)
        async with self._units(org_id) as unit:
            await unit.store.save_answer(question_id, result, error)

    async def _explain(
        self, org_id: UUID, plan: str, question: str, hits: Sequence[Hit]
    ) -> tuple[dict[str, Any] | None, str | None]:
        sources = number_sources(hits)
        try:
            draft = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                prompt=build_prompt(question, sources), schema=Draft,
            )
        except (LimitReached, Unavailable) as e:
            return None, e.message  # The code that was found is still useful.
        return verify(draft, sources), None

    async def give_up(self, org_id: UUID, question_id: UUID) -> None:
        async with self._units(org_id) as unit:
            await unit.store.fail_question(question_id, "The app failed while working on this question. Ask it again.")

    async def get(self, org_id: UUID, project_id: UUID, question_id: UUID) -> Question:
        """Marks what was read from files that have changed since."""
        async with self._units(org_id) as unit:
            question = await unit.store.question(project_id, question_id)
            if question is None:
                raise NotFound(NO_QUESTION)
            paths = {hit["path"] for hit in question.result.get("hits", [])}
            digests = await unit.store.digests(project_id, paths)
        return replace(question, result=_mark_stale(question.result, digests))

    async def page(self, org_id: UUID, project_id: UUID, before: UUID | None, limit: int) -> list[QuestionInfo]:
        async with self._units(org_id) as unit:
            if await unit.store.project(project_id) is None:
                raise NotFound(NO_PROJECT)
            return await unit.store.questions(project_id, before, limit)

    async def delete(self, org_id: UUID, project_id: UUID, question_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_question(project_id, question_id):
                raise NotFound(NO_QUESTION)


async def _search(
    store: CodeStore, project: Project, question: str, embedding: list[float]
) -> tuple[list[Ranked[UUID]], list[Hit]]:
    matches = await store.word_matches(project.id, question_words(question))
    rankings = {
        "symbol": await store.named(project.id, named_symbols(question), POOL),
        "keyword": rank_words(matches, project.pieces, await store.average_length(project.id)),
        "semantic": await store.nearest(project.id, embedding, POOL),
    }
    found = await store.hits(project.id, {key for keys in rankings.values() for key in keys})
    ranked = fuse(question, rankings, {key: hit.path for key, hit in found.items()})
    return ranked, [found[r.key] for r in ranked]


def _notice(project: Project, found: Sequence[Ranked[UUID]]) -> str | None:
    """What makes the search less reliable than usual."""
    if project.status is not ProjectStatus.READY:
        return "A new upload was not fully read when this was answered, so code may be missing. Ask again later."
    if project.embedded < project.pieces:
        return f"Search by meaning is ready for {project.embedded:,} of {project.pieces:,} pieces. Ask again later."
    if found and all(r.found_by == ["semantic"] for r in found):
        return (
            "No word of your question is in this code. These are the closest pieces by meaning, and they may have "
            "nothing to do with it. English questions work best."
        )
    return None


def _plain(ranked: Ranked[UUID], hit: Hit) -> dict[str, Any]:
    """The code itself is not kept with the question: a new upload replaces all code."""
    values = {name: value for name, value in vars(hit).items() if name != "text"}
    return values | {"id": str(hit.id), "score": ranked.score, "found_by": ranked.found_by}


def _mark_stale(result: Mapping[str, Any], digests: Mapping[str, str]) -> dict[str, Any]:
    def mark(item: Mapping[str, Any]) -> dict[str, Any]:
        return {**item, "stale": digests.get(item["path"]) != item["digest"]}

    marked = {**result, "hits": [mark(h) for h in result.get("hits", [])]}
    if answer := result.get("answer"):
        claims = [{**c, "citations": [mark(x) for x in c["citations"]]} for c in answer["claims"]]
        marked["answer"] = {**answer, "claims": claims}
    return marked
