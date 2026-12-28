import os

import pytest

from insider_bot.judge import create_jev_client
from insider_bot.web.near import NearJudge

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("TYPESAFE_API_KEY"), reason="TYPESAFE_API_KEY が未設定"),
]


@pytest.mark.parametrize(
    ("topic", "word", "low", "high"),
    [
        ("りんご", "林檎", 100, 100),
        ("りんご", "みかん", 65, 85),
        ("車", "タイヤ", 70, 88),
        ("りんご", "赤", 60, 80),
        ("りんご", "スーパー", 35, 60),
        ("りんご", "会議", 0, 10),
    ],
)
async def test_jev_scores_nearness(topic, word, low, high):
    async with create_jev_client(os.environ["TYPESAFE_API_KEY"], 10) as client:
        assert low <= await NearJudge(client, 10).percent(topic, word) <= high
