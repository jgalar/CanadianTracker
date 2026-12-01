"""Fetch backend running requests in Chromium, driven through the Chrome
DevTools Protocol (CDP).

The browser is not started by this module, it must already be running."""

from __future__ import annotations

import json
import logging
import shlex
import shutil
import time
from collections.abc import Mapping
from pathlib import Path

import websockets.exceptions
import websockets.sync.client

from canadiantracker import tjson
from canadiantracker.fetch.base import (
    DEFAULT_TIMEOUT,
    Fetcher,
    FetchError,
    FetcherUnavailableError,
    Response,
)

logger = logging.getLogger(__name__)

SITE_URL = "https://www.canadiantire.ca/"

_EXECUTABLE_NAMES = (
    "chromium",
    "chromium-browser",
    "google-chrome-stable",
    "google-chrome",
)

_PAGE_LOAD_TIMEOUT = 60.0

# Headers that a page is not allowed to set, the browser provides its own.
_FORBIDDEN_HEADERS = {"dnt", "referer"}

# Function evaluated in the page to send a request.
_FETCH_FUNCTION = """
async ({url, method, headers, body, timeoutMs}) => {
    const response = await fetch(url, {
        method, headers, body, signal: AbortSignal.timeout(timeoutMs),
    });
    return {
        status: response.status,
        text: await response.text(),
        // null for a cross-origin response not exposing the header.
        retryAfter: response.headers.get("retry-after"),
    };
}
"""


def start_command(profile_dir: Path) -> str:
    """Return the command line starting a browser that we can connect to."""
    executable = next(filter(shutil.which, _EXECUTABLE_NAMES), _EXECUTABLE_NAMES[0])
    return shlex.join(
        [
            executable,
            f"--user-data-dir={profile_dir}",
            # Listen on a free port, only reachable from the local host.
            "--remote-debugging-port=0",
        ]
    )


class _CdpConnection:
    """A connection to the DevTools Protocol endpoint of a browser."""

    def __init__(self, url: str):
        self._websocket = websockets.sync.client.connect(url, max_size=None, proxy=None)
        self._last_id = 0

    def call(
        self,
        method: str,
        params: dict | None = None,
        session_id: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> tjson.ObjVal:
        """Call a CDP method and return its result."""
        self._last_id += 1
        message: dict = {"id": self._last_id, "method": method, "params": params or {}}
        if session_id is not None:
            message["sessionId"] = session_id

        deadline = time.monotonic() + timeout
        try:
            self._websocket.send(json.dumps(message))

            # Skip events, and replies to calls we gave up on.
            while True:
                remaining = max(deadline - time.monotonic(), 0)
                data = self._websocket.recv(timeout=remaining, decode=True)
                reply = tjson.loads(data, tjson.ObjVal)
                # Events don't have an ID.
                reply_id = reply.opt_at("id", tjson.IntVal)
                if reply_id is not None and reply_id.val == self._last_id:
                    break
        except TimeoutError as e:
            raise FetchError(f"Timeout waiting for the reply to {method}") from e
        except websockets.exceptions.WebSocketException as e:
            raise FetchError(f"Lost the connection to Chromium: {e}") from e

        if "error" in reply:
            error = reply.at("error", tjson.ObjVal).at("message", tjson.StrVal)
            raise FetchError(f"{method} failed: {error}")

        return reply.at("result", tjson.ObjVal)

    def close(self):
        self._websocket.close()


class ChromiumFetcher(Fetcher):
    """Sends requests from a page of the retailer's site, loaded in Chromium.

    On the first request, connect to the running browser using the profile
    stored in `profile_dir`, and open a tab in it."""

    def __init__(self, profile_dir: str, site_url: str = SITE_URL):
        self._profile_dir = Path(profile_dir).resolve()
        self._site_url = site_url

        self._connection: _CdpConnection | None = None
        self._target_id: str | None = None
        self._session_id: str | None = None

    def get(
        self,
        url: str,
        headers: Mapping[str, str],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        return self._fetch("GET", url, headers, None, timeout)

    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Response:
        headers = {**headers, "content-type": "application/json"}
        return self._fetch("POST", url, headers, json.dumps(body), timeout)

    def close(self) -> None:
        """Close our tab and disconnect, leaving the browser running."""
        if self._connection is None:
            return

        if self._target_id is not None:
            try:
                self._connection.call(
                    "Target.closeTarget", {"targetId": self._target_id}, timeout=5
                )
            except FetchError as e:
                logger.debug(f"Failed to close the tab: {e}")

        self._connection.close()
        self._connection = None
        self._target_id = None
        self._session_id = None

    def _fetch(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: str | None,
        timeout: float,
    ) -> Response:
        if self._connection is None:
            self._open_site()

        arguments = {
            "url": url,
            "method": method,
            "headers": {
                name: value
                for name, value in headers.items()
                if name.lower() not in _FORBIDDEN_HEADERS
            },
            "body": body,
            "timeoutMs": int(timeout * 1000),
        }

        try:
            result = self._evaluate(
                f"({_FETCH_FUNCTION})({json.dumps(arguments)})", timeout + 5
            )
        except FetchError:
            # The tab or the browser may be gone, start over next time.
            self.close()
            raise

        # Value returned by _FETCH_FUNCTION.
        assert isinstance(result, tjson.ObjVal)
        retry_after = result.at("retryAfter", tjson.Val)
        return Response(
            result.at("status", tjson.IntVal).val,
            result.at("text", tjson.StrVal).val,
            retry_after.val if isinstance(retry_after, tjson.StrVal) else None,
        )

    def _evaluate(
        self, expression: str, timeout: float = DEFAULT_TIMEOUT
    ) -> tjson.Val | None:
        """Evaluate a JavaScript expression in the page and return its value, or
        None if it has none."""
        assert self._connection is not None
        reply = self._connection.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            session_id=self._session_id,
            timeout=timeout,
        )

        if "exceptionDetails" in reply:
            details = reply.at("exceptionDetails", tjson.ObjVal)
            description = None
            exception = details.opt_at("exception", tjson.ObjVal)
            if exception is not None:
                description = exception.opt_at("description", tjson.StrVal)

            text = description or details.at("text", tjson.StrVal)
            # Only keep the message, not the JavaScript stack trace.
            message = text.val.splitlines()[0]
            raise FetchError(f"Request failed: {message}")

        return reply.at("result", tjson.ObjVal).get("value")

    def _open_site(self):
        """Connect to the browser and open a tab on the retailer's site.

        Requests must come from a page of the site for the API to allow them."""
        self._connection = self._connect()

        try:
            target = self._connection.call(
                "Target.createTarget", {"url": "about:blank"}
            )
            self._target_id = target.at("targetId", tjson.StrVal).val
            session = self._connection.call(
                "Target.attachToTarget",
                {"targetId": self._target_id, "flatten": True},
            )
            self._session_id = session.at("sessionId", tjson.StrVal).val

            result = self._connection.call(
                "Page.navigate",
                {"url": self._site_url},
                session_id=self._session_id,
                timeout=_PAGE_LOAD_TIMEOUT,
            )
            if "errorText" in result:
                error = result.at("errorText", tjson.StrVal)
                raise FetchError(f"Failed to load {self._site_url}: {error}")

            self._wait_for_page()
        except FetchError:
            self.close()
            raise

    def _wait_for_page(self):
        deadline = time.monotonic() + _PAGE_LOAD_TIMEOUT
        loaded = "location.href !== 'about:blank' && document.readyState === 'complete'"

        while time.monotonic() < deadline:
            try:
                value = self._evaluate(loaded)
                if isinstance(value, tjson.BoolVal) and value.val:
                    return
            except FetchError as e:
                # Happens if the page is being replaced as we evaluate.
                logger.debug(f"Waiting for the page to load: {e}")

            time.sleep(0.2)

        raise FetchError(f"Timeout loading {self._site_url}")

    def _connect(self) -> _CdpConnection:
        """Connect to the browser using our profile.

        Raise FetcherUnavailableError if there is none."""
        # A browser started with remote debugging enabled writes its port and
        # endpoint to this file.  The file may be left over from an old instance.
        port_file = self._profile_dir / "DevToolsActivePort"
        try:
            port, path = port_file.read_text().split()
            return _CdpConnection(f"ws://127.0.0.1:{port}{path}")
        except (OSError, ValueError, websockets.exceptions.WebSocketException) as e:
            logger.debug(f"Failed to connect to Chromium: {e}")
            raise FetcherUnavailableError(
                "Chromium is not available. Start it with:\n\n"
                f"  {start_command(self._profile_dir)}\n\n"
                "If it is already running without remote debugging, quit it first."
            ) from e
