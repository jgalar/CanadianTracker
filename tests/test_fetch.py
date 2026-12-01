import datetime
import email.utils
import http.server
import json
import pathlib
import random
import shutil
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator, Mapping

import pytest

from canadiantracker import fetch, tjson


@pytest.fixture(autouse=True)
def isolated_from_environment():
    """These tests send requests, to a local server: don't forbid them."""


class _Handler(http.server.BaseHTTPRequestHandler):
    """Reply with a description of the request."""

    def do_GET(self):
        self._reply()

    def do_POST(self):
        self._reply()

    def _reply(self):
        length = int(self.headers.get("content-length", 0))
        data = json.dumps(
            {
                "method": self.command,
                "path": self.path,
                "header": self.headers.get("x-test"),
                "body": self.rfile.read(length).decode(),
                # Larger than the default WebSocket message size limit.
                "padding": "é" * 2_000_000 if self.path == "/large" else "",
            }
        ).encode()
        status = {"/missing": 404, "/busy": 429}.get(self.path, 200)
        self.send_response(status)
        if status == 429:
            self.send_header("retry-after", "7")
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object):
        pass


@pytest.fixture
def server_url() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def _find_chromium() -> str | None:
    return shutil.which("chromium") or shutil.which("google-chrome-stable")


@pytest.fixture
def browser_profile(tmp_path: pathlib.Path) -> Iterator[pathlib.Path]:
    """Run a headless Chromium with remote debugging, yield its profile."""
    executable = _find_chromium()
    if executable is None:
        pytest.skip("Chromium is not installed")

    process = subprocess.Popen(
        [
            executable,
            f"--user-data-dir={tmp_path}",
            "--remote-debugging-port=0",
            "--no-first-run",
            "--headless=new",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    port_file = tmp_path / "DevToolsActivePort"
    deadline = time.monotonic() + 30
    while not (port_file.exists() and len(port_file.read_text().split()) == 2):
        assert time.monotonic() < deadline
        assert process.poll() is None
        time.sleep(0.1)

    yield tmp_path

    process.terminate()
    process.wait(timeout=30)


@pytest.fixture(params=["curl", "chromium"])
def fetcher(request: pytest.FixtureRequest, server_url: str) -> Iterator[fetch.Fetcher]:
    instance: fetch.Fetcher
    if request.param == "curl":
        instance = fetch.CurlFetcher()
    else:
        profile = request.getfixturevalue("browser_profile")
        instance = fetch.ChromiumFetcher(str(profile), site_url=server_url + "/")

    with instance:
        yield instance


def _count_tabs(profile: pathlib.Path) -> int:
    port = (profile / "DevToolsActivePort").read_text().split()[0]
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list") as response:
        return sum(target["type"] == "page" for target in json.load(response))


def test_chromium_only_closes_its_tab(browser_profile: pathlib.Path, server_url: str):
    tabs = _count_tabs(browser_profile)

    # Use two fetchers in a row: the browser must survive the first one.
    for _ in range(2):
        with fetch.ChromiumFetcher(str(browser_profile), server_url + "/") as f:
            assert f.get(server_url + "/foo", headers={}).ok
            assert _count_tabs(browser_profile) == tabs + 1

        # The tab closes asynchronously.
        deadline = time.monotonic() + 10
        while _count_tabs(browser_profile) != tabs:
            assert time.monotonic() < deadline
            time.sleep(0.1)


# Without a port file, and with one pointing where nothing listens.
@pytest.mark.parametrize("port_file", [None, "1\n/devtools/browser/gone"])
def test_chromium_unavailable(tmp_path: pathlib.Path, port_file: str | None):
    if port_file is not None:
        (tmp_path / "DevToolsActivePort").write_text(port_file)

    with fetch.ChromiumFetcher(str(tmp_path)) as f:
        with pytest.raises(
            fetch.FetcherUnavailableError, match="--remote-debugging-port=0"
        ):
            f.get("http://127.0.0.1:1/", headers={})


class _Clock:
    """A clock which only moves when sleeping or told to."""

    def __init__(self):
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float):
        self.now += seconds


class _TimedFetcher(fetch.Fetcher):
    """Records when requests are sent, each taking `duration` seconds."""

    def __init__(self, clock: _Clock):
        self.clock = clock
        self.duration = 0.0
        self.starts: list[float] = []
        self.closed = False
        # The responses to give, before successful ones.
        self.responses: list[fetch.Response] = []

    def get(
        self, url: str, headers: Mapping[str, str], timeout: float = 0
    ) -> fetch.Response:
        self.starts.append(self.clock.now)
        self.clock.now += self.duration
        if url == "fail":
            raise fetch.FetchError("failed")
        if self.responses:
            return self.responses.pop(0)
        return fetch.Response(200, url)

    def post(
        self,
        url: str,
        headers: Mapping[str, str],
        body: dict[str, object],
        timeout: float = 0,
    ) -> fetch.Response:
        return self.get(url, headers, timeout)

    def close(self):
        self.closed = True


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(time, "monotonic", clock.monotonic)
    monkeypatch.setattr(time, "sleep", clock.sleep)
    # Always pick the largest jitter.
    monkeypatch.setattr(random, "uniform", lambda low, high: high)
    return clock


def test_throttle(clock: _Clock):
    inner = _TimedFetcher(clock)
    with fetch.ThrottledFetcher(inner, 2) as f:
        assert f.get("a", headers={}).text == "a"
        # Failed requests count too.
        with pytest.raises(fetch.FetchError):
            f.post("fail", headers={}, body={})

        # The time taken by a request is part of the interval.
        inner.duration = 1
        f.get("b", headers={})
        # No need to wait after a long pause.
        clock.now += 10
        f.get("c", headers={})

    assert inner.starts == [100, 103, 106, 117]
    assert inner.closed


def test_throttle_disabled(clock: _Clock):
    inner = _TimedFetcher(clock)
    f = fetch.ThrottledFetcher(inner, 0)
    f.get("a", headers={})
    f.get("b", headers={})
    assert inner.starts == [100, 100]


@pytest.mark.parametrize("status", [429, 500, 503])
def test_backoff(clock: _Clock, status: int):
    inner = _TimedFetcher(clock)
    inner.responses = [fetch.Response(status, "")] * 9
    f = fetch.ThrottledFetcher(inner, 0)
    for _ in range(11):
        f.get("a", headers={})

    delays = [b - a for a, b in zip(inner.starts, inner.starts[1:])]
    assert delays == [10, 20, 40, 80, 160, 320, 600, 600, 600, 0]

    # A success started the progression over.
    inner.responses = [fetch.Response(status, "")]
    f.get("a", headers={})
    f.get("a", headers={})
    assert inner.starts[-1] - inner.starts[-2] == 10


@pytest.mark.parametrize("status", [200, 400, 403, 404])
def test_no_backoff(clock: _Clock, status: int):
    inner = _TimedFetcher(clock)
    inner.responses = [fetch.Response(status, "", "100")]
    f = fetch.ThrottledFetcher(inner, 0)
    f.get("a", headers={})
    f.get("a", headers={})
    assert inner.starts == [100, 100]


@pytest.mark.parametrize(
    "retry_after, delay",
    [
        ("120", 120),
        # Shorter than the backoff.
        ("1", 10),
        # Too long.
        ("100000", 3600),
        # A date in the past.
        ("Wed, 21 Oct 2015 07:28:00 GMT", 10),
        ("soon", 10),
        ("", 10),
    ],
)
def test_retry_after(clock: _Clock, retry_after: str, delay: float):
    inner = _TimedFetcher(clock)
    inner.responses = [fetch.Response(429, "", retry_after)]
    f = fetch.ThrottledFetcher(inner, 2)
    f.get("a", headers={})
    f.get("a", headers={})
    assert inner.starts[1] - inner.starts[0] == delay


def test_retry_after_date(clock: _Clock):
    date = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5)
    inner = _TimedFetcher(clock)
    inner.responses = [
        fetch.Response(503, "", email.utils.format_datetime(date, usegmt=True))
    ]
    f = fetch.ThrottledFetcher(inner, 0)
    f.get("a", headers={})
    f.get("a", headers={})
    assert 290 < inner.starts[1] - inner.starts[0] <= 300


def test_response_retry_after(fetcher: fetch.Fetcher, server_url: str):
    assert fetcher.get(server_url + "/foo", headers={}).retry_after is None
    response = fetcher.get(server_url + "/busy", headers={})
    assert response.status_code == 429
    assert response.retry_after == "7"


def test_max_requests(clock: _Clock):
    inner = _TimedFetcher(clock)
    f = fetch.ThrottledFetcher(inner, 2, max_requests=2)
    f.get("a", headers={})
    with pytest.raises(fetch.FetchError):
        f.get("fail", headers={})

    end = clock.now
    with pytest.raises(fetch.BudgetExhaustedError, match="2 request"):
        f.get("a", headers={})

    assert len(inner.starts) == 2
    # No pointless wait.
    assert clock.now == end


def test_max_duration(clock: _Clock):
    inner = _TimedFetcher(clock)
    f = fetch.ThrottledFetcher(inner, 2, max_duration=7)
    for _ in range(3):
        f.get("a", headers={})

    # The next one would start 9 seconds in.
    with pytest.raises(fetch.BudgetExhaustedError, match="time limit"):
        f.get("a", headers={})

    assert inner.starts == [100, 103, 106]
    assert clock.now == 106


def test_max_duration_backoff(clock: _Clock):
    inner = _TimedFetcher(clock)
    inner.responses = [fetch.Response(429, "")]
    f = fetch.ThrottledFetcher(inner, 0, max_duration=5)
    f.get("a", headers={})
    with pytest.raises(fetch.BudgetExhaustedError):
        f.get("a", headers={})

    assert clock.now == 100


def _field(response: fetch.Response, key: str) -> str:
    return response.json().at(key, tjson.StrVal).val


def test_get(fetcher: fetch.Fetcher, server_url: str):
    response = fetcher.get(server_url + "/foo?a=1;b=2", headers={"x-test": "bar"})
    assert response.status_code == 200
    assert response.ok
    assert _field(response, "method") == "GET"
    assert _field(response, "path") == "/foo?a=1;b=2"
    assert _field(response, "header") == "bar"


def test_post(fetcher: fetch.Fetcher, server_url: str):
    response = fetcher.post(server_url + "/foo", headers={}, body={"a": [1]})
    assert _field(response, "method") == "POST"
    assert json.loads(_field(response, "body")) == {"a": [1]}


def test_error_status(fetcher: fetch.Fetcher, server_url: str):
    response = fetcher.get(server_url + "/missing", headers={})
    assert response.status_code == 404
    assert not response.ok


def test_large_response(fetcher: fetch.Fetcher, server_url: str):
    response = fetcher.get(server_url + "/large", headers={})
    assert len(_field(response, "padding")) == 2_000_000


def test_connection_failure(fetcher: fetch.Fetcher, server_url: str):
    # Nothing listens on port 1.
    with pytest.raises(fetch.FetchError):
        fetcher.get("http://127.0.0.1:1/", headers={})

    # The fetcher is still usable.
    assert fetcher.get(server_url + "/foo", headers={}).ok
