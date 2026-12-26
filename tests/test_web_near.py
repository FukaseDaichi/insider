import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from typesafe_sdk import TypeSafeError

from insider_bot.judge import JudgeError
from insider_bot.web.near import MAX_IN_FLIGHT, NearJudge, add_near_routes, to_percent
from insider_bot.web.server import STATIC_DIR


class FakeClient:
    def __init__(self, score=2.0, probabilities=None, error=None, gate=None):
        self.answer = SimpleNamespace(score=score, probabilities=probabilities or {0: 0, 1: 0, 2: 1, 3: 0, 4: 0})
        self.error, self.gate = error, gate
        self.states = []

    async def system_one(self, *, state, questions):
        self.states.append(state)
        if self.gate is not None:
            await self.gate.wait()
        if self.error:
            raise self.error
        return SimpleNamespace(scores={"near": self.answer})


@contextlib.asynccontextmanager
async def serve(jev):
    app = web.Application()
    add_near_routes(app, NearJudge(jev, 10), STATIC_DIR / "near.html")
    async with TestClient(TestServer(app)) as client:
        yield client


def ask(client, topic="りんご", word="果物"):
    return client.post("/api/near/judge", json={"topic": topic, "word": word})


@pytest.mark.parametrize(
    ("score", "probabilities", "want"),
    [
        (3.8, {0: 0, 1: 0, 2: 0, 3: 0.2, 4: 0.8}, 100),
        (0.2, {0: 0.8, 1: 0.2, 2: 0, 3: 0, 4: 0}, 0),
        (2.5, {0: 0, 1: 0, 2: 0.5, 3: 0.5, 4: 0}, 62),
        (3.99, {0: 0, 1: 0, 2: 0, 3: 0.21, 4: 0.79}, 99),
        (0.01, {0: 0.79, 1: 0.21, 2: 0, 3: 0, 4: 0}, 1),
    ],
)
def test_to_percent(score, probabilities, want):
    assert to_percent(score, probabilities) == want


async def test_the_same_word_is_100_without_jev():
    jev = FakeClient()
    assert await NearJudge(jev, 10).percent("りんご", "リンゴ") == 100
    assert jev.states == []


async def test_timeout_becomes_judge_error():
    with pytest.raises(JudgeError):
        await NearJudge(FakeClient(gate=asyncio.Event()), 0.01).percent("りんご", "果物")


async def test_page_is_served_and_hidden_from_search():
    async with serve(FakeClient()) as client:
        for path in ("/lab/near", "/lab/near/"):
            response = await client.get(path)
            assert response.status == 200
            assert response.headers["X-Robots-Tag"] == "noindex"


async def test_judge_returns_the_percent():
    jev = FakeClient()
    async with serve(jev) as client:
        response = await ask(client, " りんご ", "果物")
        assert (response.status, await response.json()) == (200, {"percent": 50})
    assert jev.states == [{"topic": "りんご", "word": "果物"}]


@pytest.mark.parametrize(("topic", "word"), [("", "果物"), ("りんご", "  "), ("りんご", "あ" * 51), ("りんご", 1)])
async def test_bad_input_is_rejected_without_jev(topic, word):
    jev = FakeClient()
    async with serve(jev) as client:
        assert (await ask(client, topic, word)).status == 400
    assert jev.states == []


async def test_failures_do_not_use_up_the_slots():
    async with serve(FakeClient(error=TypeSafeError("boom"))) as client:
        for _ in range(MAX_IN_FLIGHT + 1):
            assert (await ask(client)).status == 502


async def test_too_many_judgements_at_once_are_refused():
    gate = asyncio.Event()
    jev = FakeClient(gate=gate)
    async with serve(jev) as client:
        running = [asyncio.create_task(ask(client)) for _ in range(MAX_IN_FLIGHT)]
        async with asyncio.timeout(2):
            while len(jev.states) < MAX_IN_FLIGHT:
                await asyncio.sleep(0.01)
        assert (await ask(client)).status == 429
        gate.set()
        assert [r.status for r in await asyncio.gather(*running)] == [200] * MAX_IN_FLIGHT
