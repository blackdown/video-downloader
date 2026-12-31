"""A local HLS server, so downloads can be tested without the internet."""

import functools
import http.server
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

DURATION = 8
HEIGHTS = (180, 360)
REQUESTS = []


def ffmpeg(*args):
    # Forward slashes, because the DASH writer looks for the folder's last one
    args = [arg.as_posix() if isinstance(arg, Path) else str(arg) for arg in args]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def write_master(path, variants, audio="audio/index.m3u8"):
    lines = ["#EXTM3U",
             f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,URI="{audio}"']
    for uri, height in variants:
        lines += [f'#EXT-X-STREAM-INF:BANDWIDTH={height * 5000},RESOLUTION={height * 16 // 9}x{height},'
                  'CODECS="avc1.42c01e,mp4a.40.2",AUDIO="aud"', uri]
    path.write_text("\n".join(lines) + "\n")


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    """Folder of test streams: separate video and audio renditions, like Mux or Vimeo."""
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        pytest.skip("ffmpeg is needed for stream tests")

    root = tmp_path_factory.mktemp("site")
    hls = ["-hls_time", 1, "-hls_playlist_type", "vod"]
    for height in HEIGHTS:
        folder = root / f"v{height}"
        folder.mkdir()
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={height * 16 // 9}x{height}:r=25:d={DURATION}",
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", 25,
               *hls, folder / "index.m3u8")
    (root / "audio").mkdir()
    ffmpeg("-f", "lavfi", "-i", f"sine=440:d={DURATION}", "-c:a", "aac", *hls, root / "audio/index.m3u8")

    write_master(root / "master.m3u8", [(f"v{h}/index.m3u8", h) for h in HEIGHTS])

    # A copy of the 180p rendition with a segment missing from the middle
    broken = (root / "v180/index.m3u8").read_text().replace("index4.ts", "missing.ts")
    (root / "v180/broken.m3u8").write_text(broken)
    write_master(root / "broken.m3u8", [("v180/broken.m3u8", 180)])

    # A video-only stream that no master playlist refers to
    shutil.copytree(root / "v180", root / "orphan/deep/video")

    # Ordinary stream with the sound already in it
    (root / "muxed").mkdir()
    ffmpeg("-i", root / "v180/index.m3u8", "-i", root / "audio/index.m3u8", "-c", "copy",
           *hls, root / "muxed/index.m3u8")

    ffmpeg("-f", "lavfi", "-i", f"sine=440:d={DURATION}", "-c:a", "libopus", root / "audio.webm")

    ffmpeg("-i", root / "muxed/index.m3u8", "-c", "copy", root / "clip.mp4")
    (root / "dash").mkdir()
    ffmpeg("-i", root / "clip.mp4", "-c", "copy", "-f", "dash", root / "dash/video.mpd")
    assert list((root / "dash").glob("chunk*")), "ffmpeg put the DASH segments somewhere else"

    (root / "page.html").write_text(
        '<html><head><title>Lesson page</title></head><body><video>'
        '<source src="/master.m3u8" type="application/x-mpegURL"></video></body></html>')
    return root


@pytest.fixture(scope="session")
def server(site):
    class Handler(http.server.SimpleHTTPRequestHandler):
        """Serves the site. Anything under /members/ needs the login cookie."""

        def do_GET(self):
            cookie = self.headers.get("Cookie") or ""
            REQUESTS.append((self.headers["Host"].split(":")[0], self.path, cookie))
            if self.path.startswith("/slow"):
                time.sleep(20)
            if self.path.startswith("/members/"):
                if "session=secret" not in cookie:
                    return self.send_error(403)
                self.path = self.path.removeprefix("/members")
            super().do_GET()

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(site)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


@pytest.fixture
def requests_seen():
    """(host, path, cookies) of everything asked of the test server in this test."""
    REQUESTS.clear()
    return REQUESTS
