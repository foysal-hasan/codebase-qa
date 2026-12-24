import asyncio
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.domain.plans import PLANS
from foundation.infrastructure.embeddings import LocalEmbedder
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.codebase_qa.application import indexing
from products.codebase_qa.application.indexing import Indexing
from products.codebase_qa.application.projects import Projects
from products.codebase_qa.application.questions import Questions
from products.codebase_qa.infrastructure import store
from products.codebase_qa.module import load_sample
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/codebase-qa/projects"
CODE = {
    "app/pay.py": (
        'API_KEY = "hunter2"\n\n\ndef charge(card):\n    """Charge the card once."""\n    return send(card)\n'
    ),
    "app/mail.py": "def send(card):\n    return card\n",
}
TABLES = ("codebase_qa_projects", "codebase_qa_files", "codebase_qa_pieces", "codebase_qa_questions")


def pack(files: dict[str, str]) -> dict[str, tuple[str, bytes]]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return {"file": ("code.zip", buffer.getvalue())}


def draft(quote: str, source: str = "S1") -> dict[str, Any]:
    return {"answerable": True, "gap": "", "claims": [
        {"text": "It charges once.", "citations": [{"source": source, "quote": quote}]}]}


async def add(world: World, client: httpx.AsyncClient, files: dict[str, str] = CODE) -> str:
    response = await client.post(BASE, files=pack(files))
    assert response.status_code == 202 and response.json()["status"] == "indexing", response.text
    await world.work()
    return f"{BASE}/{response.json()['id']}"


async def ask(world: World, client: httpx.AsyncClient, url: str, text: str, explain: bool = False) -> dict[str, Any]:
    response = await client.post(f"{url}/questions", json={"text": text, "explain": explain})
    assert response.status_code == 202 and response.json()["status"] == "working", response.text
    await world.work()
    return (await client.get(f"{url}/questions/{response.json()['id']}")).json()


async def test_from_upload_to_checked_answer(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    sample = (await client.post(f"{BASE}/sample")).json()
    url = f"{BASE}/{sample['id']}"
    assert (await client.post(f"{url}/questions", json={"text": "Where?"})).status_code == 409
    await world.work()
    project = (await client.get(url)).json()
    assert (project["status"], project["files"], project["pieces"], project["embedded"]) == ("ready", 10, 42, 42)
    world.model.answers = [draft("except TimeoutError:\n    time.sleep(2**attempt)")]
    found = await ask(world, client, url, "What does charge_card do after a timeout?", explain=True)
    best = found["result"]["hits"][0]
    assert best["name"] == "PaymentClient.charge_card" and set(best["found_by"]) == {"symbol", "keyword", "semantic"}
    cite = found["result"]["answer"]["claims"][0]["citations"][0]
    shown = (await client.get(f"{url}/lines", params={"path": cite["path"], "start": cite["start"], "count": 2})).json()
    assert shown["lines"][0].strip() == "except TimeoutError:"
    assert cite["end"] == cite["start"] + 1 and not cite["stale"]
    listed = (await client.get(f"{url}/questions")).json()
    assert [q["text"] for q in listed] == ["What does charge_card do after a timeout?"]
    assert (await client.delete(f"{url}/questions/{found['id']}")).status_code == 204
    assert (await client.delete(url)).status_code == 204 and (await client.get(url)).status_code == 404


async def test_definitions_with_callers_and_callees(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    assert (await client.get(f"{url}/symbols", params={"q": "%"})).json() == []
    names = [s["name"] for s in (await client.get(f"{url}/symbols")).json()]
    assert sorted(names) == ["charge", "send"]
    [charge] = (await client.get(f"{url}/symbols", params={"q": "CHARGE"})).json()
    detail = (await client.get(f"{url}/symbols/{charge['id']}")).json()
    assert [s["name"] for s in detail["callees"]] == ["send"] and detail["callers"] == []
    send = (await client.get(f"{url}/symbols/{detail['callees'][0]['id']}")).json()
    assert [s["name"] for s in send["callers"]] == ["charge"]
    first = (await client.get(f"{url}/symbols?limit=1")).json()
    rest = (await client.get(f"{url}/symbols?limit=1&after={first[0]['id']}")).json()
    assert {first[0]["name"], rest[0]["name"]} == {"charge", "send"}


async def test_a_new_upload_replaces_the_code_and_marks_old_answers(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    world.model.answers = [draft("return send(card)")]
    asked = await ask(world, client, url, "How does `charge` work?", explain=True)
    assert asked["result"]["answer"]["answerable"]
    pay, mail = CODE["app/pay.py"].replace("once", "twice"), CODE["app/mail.py"]
    new = {"app-2/pay.py": pay, "app-2/mail.py": mail, "app-2/x.py": "y = 1"}
    uploads = [client.put(f"{url}/code", files=pack(new), data={"version": "1"}) for _ in range(3)]
    assert sorted(r.status_code for r in await asyncio.gather(*uploads)) == [202, 409, 409]
    await world.work()
    project = (await client.get(url)).json()
    assert project["changes"] == {"added": 1, "changed": 1, "deleted": 0, "unchanged": 1} and project["version"] == 2
    assert (project["pieces"], project["embedded"]) == (4, 4)
    after = (await client.get(f"{url}/questions/{asked['id']}")).json()["result"]
    stale = {h["path"]: h["stale"] for h in after["hits"]}
    assert stale == {"pay.py": True, "mail.py": False} and after["answer"]["claims"][0]["citations"][0]["stale"]
    assert (await client.get(f"{url}/lines?path=pay.py")).json()["lines"][4].endswith('card twice."""')
    await client.put(f"{url}/code", files=pack({"mail.py": mail, "z.py": "y = 1"}), data={"version": "2"})
    assert (await client.get(f"{url}/lines?path=pay.py")).status_code == 404


async def test_credentials_are_neither_saved_nor_sent(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    assert (await client.get(url)).json()["redacted"] == 1
    world.model.answers = [draft("return send(card)")]
    await ask(world, client, url, "What is API_KEY? password=hunter2", explain=True)
    assert "API_KEY" in world.model.prompts[0] and "hunter2" not in world.model.prompts[0]
    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        for table in TABLES:
            assert "hunter2" not in str(await (await db.execute(f"SELECT * FROM {table}")).fetchall())


async def test_invented_quotes_are_shown_as_rejected(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    world.model.answers = [draft("os.remove(card)")]
    answer = (await ask(world, client, url, "How does charge work?", explain=True))["result"]["answer"]
    assert not answer["answerable"] and answer["claims"][0]["rejected"][0]["reason"] == "quote not found in the source"


async def test_without_ai_the_code_is_still_found(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    for answers, message in (([], "not switched on"), ([Unavailable("The AI is busy.")], "busy")):
        world.model.answers = list(answers)
        found = await ask(world, client, url, "How does charge work?", explain=True)
        assert found["status"] == "ready" and message in found["error"]
        assert found["result"]["hits"] and found["result"]["answer"] is None
    world.model.prompts.clear()
    assert (await ask(world, client, url, "How does charge work?"))["error"] is None and world.model.prompts == []


async def test_answers_say_when_the_search_was_weak(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    assert (await ask(world, client, url, "How does charge work?"))["result"]["notice"] is None
    assert "No word" in (await ask(world, client, url, "Where is the pizza oven?"))["result"]["notice"]
    asked = (await client.post(f"{url}/questions", json={"text": "How does charge work?"})).json()
    assert (await client.put(f"{url}/code", files=pack(CODE), data={"version": "1"})).status_code == 202
    await world.work()
    after = (await client.get(f"{url}/questions/{asked['id']}")).json()
    assert "not fully read" in after["result"]["notice"]


async def test_bad_uploads_and_input(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    for bad in ({"file": ("a.zip", b"nonsense")}, pack({"../a.py": "x"}), pack({"a.png": "x"})):
        assert (await client.post(BASE, files=bad)).status_code == 422
    url = await add(world, client)
    assert (await client.put(f"{url}/code", files=pack(CODE), data={"version": "0"})).status_code == 422
    for body in ({"text": ""}, {"text": "    "}, {"text": "x" * 2001}, {"text": "abc\x00"}):
        assert (await client.post(f"{url}/questions", json=body)).status_code == 422
    for path in ("../secret", "/etc/hosts", ".env", "app/pay.py"):
        assert (await client.get(f"{url}/lines", params={"path": path})).status_code == 404
    for odd in ('"', "NEAR( OR *", "the", "ünïcode ☃", "a" * 500, "%s %(x)s"):
        assert (await ask(world, client, url, odd.ljust(3)))["status"] == "ready" if len(odd) > 2 else True


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    url = await add(world, ann)
    question = (await ask(world, ann, url, "How does charge work?"))["id"]
    symbol = (await ann.get(f"{url}/symbols")).json()[0]["id"]
    attempts = [
        bob.get(url), bob.delete(url), bob.put(f"{url}/code", files=pack(CODE), data={"version": "1"}),
        bob.get(f"{url}/lines?path=pay.py"), bob.get(f"{url}/symbols"), bob.get(f"{url}/symbols/{symbol}"),
        bob.post(f"{url}/questions", json={"text": "What?"}), bob.get(f"{url}/questions"),
        bob.get(f"{url}/questions/{question}"), bob.delete(f"{url}/questions/{question}"),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert (await bob.get(BASE)).json() == []
    other = await add(world, bob, {"other.py": "def charge(): pass"})
    hits = (await ask(world, bob, other, "charge card"))["result"]["hits"]
    assert {h["path"] for h in hits} == {"other.py"}


async def test_the_database_itself_separates_customers(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    await ask(world, client, await add(world, client), "How does charge work?")
    async with world.services.database.transaction() as db:
        for table in TABLES:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] == 0
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    async with world.services.database.transaction(org) as db:
        for table in TABLES:
            assert (await (await db.execute(f"SELECT count(*) AS n FROM {table}")).fetchone())["n"] > 0


async def test_plan_limits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 3}))
    small = {"a.py": "def a(): pass\ndef b(): pass"}
    first, second = await add(world, client, small), await add(world, client, small)
    assert (await client.get(first)).json()["status"] == "ready"
    failed = (await client.get(second)).json()
    assert failed["status"] == "failed" and "3 pieces" in failed["error"]
    assert (await client.post(f"{second}/questions", json={"text": "What?"})).status_code == 409
    assert (await client.post(BASE, files=pack({"a.py": "x" * 6000}))).status_code == 402
    fits = {"files": pack({"a.py": "def a(): pass"}), "data": {"version": "1"}}
    assert (await client.put(f"{second}/code", **fits)).status_code == 202
    await world.work()
    assert (await client.get(second)).json()["status"] == "ready"
    page = (await client.get(f"{BASE}?limit=1")).json()
    rest = (await client.get(f"{BASE}?limit=5&before={page[0]['id']}")).json()
    assert len(page) == len(rest) == 1


async def test_work_in_batches_and_a_limit_on_questions(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indexing, "FILES_AT_ONCE", 1)
    monkeypatch.setattr(indexing, "PIECES_AT_ONCE", 1)
    monkeypatch.setattr(store, "MAX_QUESTIONS", 2)
    client = await world.sign_up("sam@example.com")
    url = await add(world, client)
    project = (await client.get(url)).json()
    assert project["pieces"] == project["embedded"] == 3
    for i in range(4):
        await client.post(f"{url}/questions", json={"text": f"Question {i}"})
    listed = (await client.get(f"{url}/questions?limit=1")).json()
    rest = (await client.get(f"{url}/questions?before={listed[0]['id']}")).json()
    assert [q["text"] for q in listed + rest] == ["Question 3", "Question 2"]


async def test_stale_and_failing_jobs(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    created = (await client.post(BASE, files=pack(CODE))).json()
    url = f"{BASE}/{created['id']}"
    newer = pack({"only.py": "def only(): pass"})
    assert (await client.put(f"{url}/code", files=newer, data={"version": "1"})).status_code == 202
    await world.work()
    project = (await client.get(url)).json()
    assert (project["status"], project["pieces"], project["version"]) == ("ready", 1, 2)
    world.model.answers = [RuntimeError("bug")] * MAX_ATTEMPTS
    asked = (await client.post(f"{url}/questions", json={"text": "What does only do?", "explain": True})).json()
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    after = (await client.get(f"{url}/questions/{asked['id']}")).json()
    assert after["status"] == "failed" and "app failed" in after["error"]


async def test_search_quality_with_real_embeddings(world: World) -> None:
    """20 labelled questions about the sample shop. They guard against regressions; they do not predict how
    well the search does on other code."""
    async with world.services.database.transaction() as db:
        cursor = await db.execute("INSERT INTO organizations (name) VALUES ('Eval') RETURNING id")
        org = (await cursor.fetchone())["id"]
    units, embedder = store.PostgresCodeUnits(world.services.database), LocalEmbedder()
    projects, questions = Projects(units), Questions(units, embedder, world.model)
    project = await projects.add_upload(org, "Sample", load_sample(), "test")
    await Indexing(units, embedder).index(org, project.id, 1)
    await Indexing(units, embedder).embed(org, project.id, 1)
    labelled = json.loads((Path(__file__).parents[1] / "codebase_qa_questions.json").read_text())
    ranks = []
    for item in labelled:
        asked = await questions.ask(org, project.id, item["q"], False, "test")
        await questions.answer(org, project.id, asked.id)
        hits = (await questions.get(org, project.id, asked.id)).result["hits"]
        titles = [f"{h['path']}#{h['name']}" for h in hits]
        ranks.append(next((n for n, t in enumerate(titles, 1) if t in item["expect"]), 99))
    first, third = sum(r == 1 for r in ranks), sum(r <= 3 for r in ranks)
    print(f"\nfirst result right: {first} of {len(ranks)}, among the first three: {third} of {len(ranks)}")
    assert first >= 14 and third >= 17
