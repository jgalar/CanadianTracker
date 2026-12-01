"""Fetch backend using curl_cffi."""

import asyncio
from collections.abc import Mapping
from typing import Literal

from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import RequestException

from canadiantracker.fetch.base import DEFAULT_TIMEOUT, Fetcher, FetchError, Response

_IMPERSONATE = "chrome136"


class CurlFetcher(Fetcher):
    """Sends requests with curl, impersonating a browser."""

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._request("GET", url, headers, None, timeout)

    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._request("POST", url, headers, body, timeout)

    def _request(
        self,
        method: Literal["GET", "POST"],
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object] | None,
        timeout: float,
    ) -> Response:
        # Use asyncio.run(), which properly handles SIGINT (Ctrl-C), unlike
        # curl_cffi's synchronous API which blocks in C code and defers signal
        # handling until the request completes.
        async def send() -> Response:
            async with AsyncSession() as session:
                response = await session.request(
                    method,
                    url,
                    headers=dict(headers),
                    json=body,
                    timeout=timeout,
                    impersonate=_IMPERSONATE,
                )
                return Response(
                    response.status_code,
                    response.text,
                    response.headers.get("retry-after"),
                )

        coroutine = send()
        try:
            return asyncio.run(coroutine)
        except RequestException as e:
            raise FetchError(str(e)) from e
        finally:
            # Avoid a warning if interrupted before the coroutine started.
            coroutine.close()
