"""Fake aiohttp session for Gamma /markets/keyset tests."""

from types import SimpleNamespace

import aiohttp


def page(markets: list, next_cursor: str | None = None) -> dict:
    payload: dict = {"markets": markets}
    if next_cursor is not None:
        payload["next_cursor"] = next_cursor
    return payload


def http_error(status: int, headers: dict | None = None) -> aiohttp.ClientResponseError:
    return aiohttp.ClientResponseError(
        request_info=SimpleNamespace(real_url="https://gamma-api.polymarket.com/markets/keyset"),
        history=(),
        status=status,
        message="HTTP error",
        headers=headers or {},
    )


class _Response:
    def __init__(self, result) -> None:
        self._result = result

    async def __aenter__(self):
        if isinstance(self._result, BaseException):
            raise self._result
        return self

    async def __aexit__(self, *exc_info):
        return False

    def raise_for_status(self) -> None:
        return None

    async def json(self):
        return self._result


class KeysetSession:
    def __init__(self, results: list) -> None:
        self._results = list(results)
        self.urls: list[str] = []
        self.params: list[dict] = []

    def get(self, url, *, params=None, **kwargs):
        self.urls.append(str(url))
        self.params.append(dict(params or {}))
        return _Response(self._results.pop(0))
