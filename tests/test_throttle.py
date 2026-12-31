"""The steady speed limit."""

import collections
import http.server
import socket
import socketserver
import threading
import time
import urllib.request

import pytest

import core.downloader as downloader
from core.downloader import VimeoDownloader
from core.throttle import SpeedLimiter

SIZE = 1_500_000


@pytest.fixture
def source():
    """A server with no limit of its own, which notes when each byte left."""
    sent = collections.Counter()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            # Or everything would leave at once, into this computer's own buffer
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
            self.send_response(200)
            self.send_header("Content-Length", str(SIZE))
            self.end_headers()
            for _ in range(SIZE // 5000):
                self.wfile.write(bytes(5000))
                sent[int(time.monotonic() * 4)] += 5000

    class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True
    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.sent = sent
    server.url = f"http://127.0.0.1:{server.server_port}/file?a=1"
    yield server
    server.shutdown()


def get(limiter, url):
    request = urllib.request.Request(url)
    request.set_proxy(limiter.url.split("//")[1], "http")
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30).read()


def test_limit_is_kept_without_bursts(source):
    with SpeedLimiter(4) as limiter:  # 500 kB/s, so three seconds
        start = time.monotonic()
        assert len(get(limiter, source.url)) == SIZE
        assert 2.5 < time.monotonic() - start < 4.5
    # The first quarter second also fills buffers. After that, no more than twice the limit.
    later = [source.sent[t] for t in sorted(source.sent)[2:]]
    assert max(later) < 2 * 125_000 + 5000, later


def test_full_speed_when_the_computer_oversleeps(source, monkeypatch):
    sleep = time.sleep
    monkeypatch.setattr("core.throttle.time.sleep", lambda seconds: sleep(seconds + 0.06))
    with SpeedLimiter(4) as limiter:
        start = time.monotonic()
        get(limiter, source.url)
        assert 2.5 < time.monotonic() - start < 4


def test_limit_covers_all_connections_together(source):
    with SpeedLimiter(16) as limiter:  # 2 MB/s for 3 MB
        start = time.monotonic()
        threads = [threading.Thread(target=get, args=(limiter, source.url)) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert 1.2 < time.monotonic() - start < 3


def test_limit_can_be_changed_while_downloading(source):
    with SpeedLimiter(1) as limiter:  # Would take twelve seconds
        threading.Timer(0.5, limiter.set_limit, (100,)).start()
        start = time.monotonic()
        get(limiter, source.url)
        assert time.monotonic() - start < 4


def test_unreachable_server_is_an_error(source):
    with SpeedLimiter(10) as limiter:
        with pytest.raises(OSError):
            get(limiter, "http://127.0.0.1:1/")


def test_download_goes_through_the_limiter(server, tmp_path, monkeypatch):
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setattr(downloader, "can_throttle", lambda: True)
    made = []

    class Watched(SpeedLimiter):
        def _wait_turn(self, size):
            made.append(size)
            super()._wait_turn(size)
    monkeypatch.setattr(downloader, "SpeedLimiter", Watched)
    d = VimeoDownloader(f"{server}/master.m3u8", skip_cookies=True)
    assert d.analyze()
    result = d.execute(str(tmp_path), "clip", speed_limit=50)
    assert result.ok and result.has_audio, result.error
    assert sum(made) > 0.8 * (tmp_path / "clip.mp4").stat().st_size
    assert d._limiter is None
