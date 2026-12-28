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
# 観点ごとに別々に採点させる。1 つの質問にまとめると、どの観点で近いのかを Jev が選んでしまい、合成の重みを決められない
ASPECTS = {
    "meaning": Score(
        instructions=(
            "`word` と `topic` の意味的距離を測ります。"
            "辞書的な定義と概念的な特徴（種類、性質、用途、見た目）は、どれだけ合致しますか？"
        ),
        criteria=[
            "定義も特徴も合致しない",
            "特徴がわずかに重なるだけ",
            "特徴のいくつかが共通する",
            "定義や特徴の多くが共通する（同じ種類の仲間など）",
            "定義が同じ（同義語、漢字・かな違い、外国語での言い方）",
        ],
    ),
    "cooccurrence": Score(
        instructions="`word` と `topic` は、一つの文章や似た文脈に、どれくらい頻繁に一緒に登場しますか？",
        criteria=[
            "一緒に登場することはほとんどない",
            "たまに一緒に登場する",
            "ときどき一緒に登場する",
            "よく一緒に登場する",
            "決まり文句や定番の組み合わせのように、とても頻繁に一緒に登場する",
        ],
    ),
    "relation": Score(
        instructions=(
            "`word` と `topic` は、どのような関係で結びついていますか？ "
            "上位・下位、同類、全体と部分、物と性質、道具と用途、原因と結果、反対などの関係の強さを答えてください。"
        ),
        criteria=[
            "結びつける関係がない",
            "間に別のものを挟んだ、間接的な関係しかない",
            "関係はあるが、ほかの多くのものとも同じ関係にある",
            "直接のはっきりした関係がある（同類、全体と部分、反対など）",
            "切り離せない関係、または同じものを指す",
        ],
    ),
}
# 共起は、よく一緒に出るだけの言葉（りんごと赤）が仲間（りんごとみかん）を上回らないよう軽くする。合計は 1
WEIGHTS = {"meaning": 0.4, "cooccurrence": 0.2, "relation": 0.4}
# 段階ごとの％。等間隔（25・50・75）では全体に低く感じるので、間の段階を高めにする
LEVEL_PERCENTS = (0, 40, 65, 85, 100)
# 平均だけでは、同じ意味でも 100% に、無関係でも 0% に届かない。
# 意味の最上段の確率がこれ以上なら 100%、最下段の確率を重みで平均した値がこれ以上なら 0% と言い切る
SAME_PROBABILITY = 0.8
UNRELATED_PROBABILITY = 0.7


def to_percent(probabilities: dict[str, dict[int, float]]) -> int:
    """観点ごとの、段階の確率から％を決める。"""
    if probabilities["meaning"][len(LEVEL_PERCENTS) - 1] >= SAME_PROBABILITY:
        return 100
    if sum(weight * probabilities[aspect][0] for aspect, weight in WEIGHTS.items()) >= UNRELATED_PROBABILITY:
        return 0
    percent = sum(
        weight * sum(p * LEVEL_PERCENTS[level] for level, p in probabilities[aspect].items())
        for aspect, weight in WEIGHTS.items()
    )
    return min(99, max(1, round(percent)))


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
                self._client.system_one(state={"topic": topic, "word": word}, questions=ASPECTS),
                timeout=self._timeout,
            )
            return to_percent({aspect: result.scores[aspect].probabilities for aspect in ASPECTS})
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
