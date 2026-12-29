import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

import bot.standalone_markets as standalone_markets
from bot.standalone_markets import GammaMarketFetchError, fetch_all_open_markets, fetch_candidate_markets
from gamma_stubs import KeysetSession, http_error, page

_END_DATE = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.asyncio
async def test_cursor_is_followed_to_the_last_page():
    session = KeysetSession([page([{"slug": "a"}], "c1"), page([{"slug": "b"}], "c2"), page([{"slug": "z"}])])

    markets = await fetch_all_open_markets(session)

    assert [m["slug"] for m in markets] == ["a", "b", "z"]
    assert [p.get("after_cursor") for p in session.params] == [None, "c1", "c2"]
    assert all(url.endswith("/markets/keyset") for url in session.urls)
    assert all(p["limit"] == "100" and "offset" not in p for p in session.params)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [aiohttp.ServerDisconnectedError(), asyncio.TimeoutError(), http_error(429), http_error(503)],
)
async def test_transient_failure_retries_same_cursor(failure):
    session = KeysetSession([page([{"slug": "a"}], "c1"), failure, page([{"slug": "b"}])])

    with patch("bot.standalone_markets.asyncio.sleep", new=AsyncMock()):
        markets = await fetch_all_open_markets(session)

    assert [m["slug"] for m in markets] == ["a", "b"]
    assert [p.get("after_cursor") for p in session.params] == [None, "c1", "c1"]


@pytest.mark.asyncio
async def test_retry_after_header_is_honoured():
    session = KeysetSession([http_error(429, {"Retry-After": "3.5"}), page([{"slug": "a"}])])

    with patch("bot.standalone_markets.asyncio.sleep", new=AsyncMock()) as sleep_mock:
        await fetch_all_open_markets(session)

    assert sleep_mock.await_args_list[0].args == (3.5,)


@pytest.mark.asyncio
async def test_exhausted_retries_raise():
    attempts = standalone_markets.PAGE_MAX_RETRIES + 1
    session = KeysetSession([aiohttp.ServerDisconnectedError() for _ in range(attempts)])

    with patch("bot.standalone_markets.asyncio.sleep", new=AsyncMock()):
        with pytest.raises(GammaMarketFetchError, match="retries_exhausted"):
            await fetch_all_open_markets(session)

    assert len(session.params) == attempts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "second_page",
    [
        http_error(422),
        http_error(404),
        [{"slug": "bare-list"}],
        {"error": "no markets key"},
        {"markets": ["not-a-dict"]},
        page([{"slug": "b"}], "c1"),
    ],
    ids=["422", "404", "list", "missing-key", "bad-row", "repeated-cursor"],
)
async def test_bad_second_page_raises(second_page):
    session = KeysetSession([page([{"slug": "a"}], "c1"), second_page])

    with pytest.raises(GammaMarketFetchError):
        await fetch_all_open_markets(session)


def _row(slug: str, event: str, **extra) -> dict:
    row = {
        "id": abs(hash(slug)) % 10_000,
        "slug": slug,
        "question": f"Will {slug} happen?",
        "conditionId": f"cond-{slug}",
        "events": [{"slug": event}] if event else [],
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": f'["yes-{slug}", "no-{slug}"]',
        "endDate": _END_DATE,
    }
    row.update(extra)
    return row


@pytest.mark.asyncio
async def test_event_siblings_on_different_pages_are_both_rejected():
    session = KeysetSession(
        [
            page([_row("first-half", "shared"), _row("solo", "solo-event")], "c1"),
            page([_row("second-half", "shared"), _row("no-event", "")]),
        ]
    )

    markets = await fetch_candidate_markets(session)

    assert sorted(m.slug for m in markets) == ["no-event", "solo"]


@pytest.mark.asyncio
async def test_sibling_that_fails_filters_still_counts_toward_its_event():
    session = KeysetSession(
        [
            page([_row("kept-looking", "shared")], "c1"),
            page([_row("neg", "shared", negRisk=True)]),
        ]
    )

    assert await fetch_candidate_markets(session) == []


@pytest.mark.asyncio
async def test_tags_are_fetched_only_for_standalone_survivors_after_the_walk():
    session = KeysetSession(
        [
            page([_row("multi-a", "multi"), _row("banned", "e1", id=1)], "c1"),
            page([_row("multi-b", "multi"), _row("allowed", "e2", id=2)]),
        ]
    )
    calls: list[tuple[int, int]] = []

    async def fake_tags(_session, market_id, **_kwargs):
        calls.append((market_id, len(session.params)))
        return [{"label": "Banned"}] if market_id == 1 else [{"label": "Politics"}]

    with patch.object(standalone_markets, "fetch_market_tags_by_id", side_effect=fake_tags):
        markets = await fetch_candidate_markets(session, excluded_keywords=frozenset({"banned"}))

    assert [m.slug for m in markets] == ["allowed"]
    assert markets[0].keyword_exclusion_blob == "politics"
    assert sorted(calls) == [(1, 2), (2, 2)]
