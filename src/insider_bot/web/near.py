"""近さ判定のテストページ（/lab/near）。お題と言葉の意味の近さを Jev に採点させ、0〜100% で返す。

どこからもリンクしない。お題も結果もサーバーには残さない。仕様は docs/near.md。
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import web
from typesafe_sdk import Score, TypeSafeError

from insider_bot.judge import JudgeError, describe_failure, normalize
from insider_bot.web.village_api import BadRequest, bad_request, read_body, text_field

log = logging.getLogger(__name__)

MAX_LENGTH = 50
# 認証なしで有料の Jev を呼べるので、同時に走る判定をサーバー全体で抑える
MAX_IN_FLIGHT = 3
# 平均だけでは同じ意味でも 97% などで止まるので、両端の段階がこの確率以上なら 100% / 0% と言い切る
EDGE_PROBABILITY = 0.8

NEARNESS = Score(
    instructions="お題 `topic` を当てる連想ゲームで、`word` はお題 `topic` にどれだけ近い言葉ですか？",
    criteria=[
        "`word` から `topic` を連想することはなく、関係がない",
        "`word` と `topic` は、同じ場面に出てくる、広い分野が同じなど、ゆるくつながる",
        (
            "`word` は `topic` とはっきり結びつくが、ほかの多くのものにも当てはまる"
            "（色・形などのありふれた特徴、属するカテゴリ、使う場所など）"
        ),
        (
            "`word` は `topic` の類似品（同じ種類の仲間、見た目や用途が似たもの）、一部や部品、"
            "`topic` ならではの特徴、反対語のどれかに当たる"
        ),
        "`word` は `topic` と同じ意味（同義語、漢字・かな違い、外国語での言い方）",
    ],
)
# 段階ごとの％。同じ意味でなくても、類似品・一部・そのものならではの特徴を言えたら高く出す
LEVEL_PERCENTS = (0, 35, 65, 85, 100)
_TOP = len(LEVEL_PERCENTS) - 1


def to_percent(probabilities: dict[int, float]) -> int:
    if probabilities[_TOP] >= EDGE_PROBABILITY:
        return 100
    if probabilities[0] >= EDGE_PROBABILITY:
        return 0
    return min(99, max(1, round(sum(p * LEVEL_PERCENTS[level] for level, p in probabilities.items()))))


class NearJudge:
    def __init__(self, client: Any, timeout: float) -> None:
        self._client = client
        self._timeout = timeout

    async def percent(self, topic: str, word: str) -> int:
        if normalize(topic) == normalize(word):
            return 100
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(
                self._client.system_one(state={"topic": topic, "word": word}, questions={"near": NEARNESS}),
                timeout=self._timeout,
            )
            return to_percent(result.scores["near"].probabilities)
        except (TypeSafeError, TimeoutError, KeyError) as error:
            raise JudgeError(describe_failure(error, time.monotonic() - started)) from error


def add_near_routes(app: web.Application, judge: NearJudge, page: Path) -> None:
    in_flight = 0

    async def show(_request: web.Request) -> web.FileResponse:
        return web.FileResponse(page, headers={"Cache-Control": "no-cache", "X-Robots-Tag": "noindex"})

    async def judge_word(request: web.Request) -> web.Response:
        nonlocal in_flight
        try:
            body = await read_body(request)
            topic = text_field(body, "topic", MAX_LENGTH).strip()
            word = text_field(body, "word", MAX_LENGTH).strip()
            if not topic or not word:
                raise BadRequest
        except BadRequest:
            return bad_request()
        if in_flight >= MAX_IN_FLIGHT:
            return web.json_response({"error": "混み合っています。少し待ってからどうぞ"}, status=429)
        in_flight += 1
        try:
            percent = await judge.percent(topic, word)
        except JudgeError as error:
            log.warning("近さを判定できませんでした: %s", error)
            return web.json_response({"error": "判定できませんでした。もう一度どうぞ"}, status=502)
        finally:
            in_flight -= 1
        return web.json_response({"percent": percent})

    app.router.add_get("/lab/near", show)
    app.router.add_get("/lab/near/", show)
    app.router.add_post("/api/near/judge", judge_word)
