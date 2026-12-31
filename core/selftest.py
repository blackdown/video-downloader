"""
Check that a packaged app really works: VideoDownloader --self-test report.txt

Everything runs against a small web server on this computer, so no internet or
login is needed. The report goes to a file because packaged apps have no console.
"""

import functools
import http.server
import platform
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

from . import browser_detect
from .auth import read_with_browser, read_with_ytdlp
from .downloader import VimeoDownloader
from .media import _run_ffmpeg
from .runtime import child_env, find_tool, get_bundled_path, get_ytdlp_command, is_frozen, no_window_flags

PAGE = """<html><head><title>Self test</title></head><body>
<script>fetch('/master.m3u8')</script></body></html>"""
MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="en",DEFAULT=YES,URI="audio.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=320x180,CODECS="avc1.42c01e,mp4a.40.2",AUDIO="a"
video.m3u8
"""


class _Handler(http.server.SimpleHTTPRequestHandler):
    slow_connections = 0
    lock = threading.Lock()

    def do_GET(self):
        if not self.path.startswith("/slow/"):
            return super().do_GET()
        # A segment that takes a minute to arrive
        with self.lock:
            _Handler.slow_connections += 1
        try:
            self.send_response(200)
            self.send_header("Content-Length", str(600 * 20000))
            self.end_headers()
            for _ in range(600):
                self.wfile.write(bytes(20000))
                time.sleep(0.1)
        except OSError:
            pass  # They hung up
        finally:
            with self.lock:
                _Handler.slow_connections -= 1

    def end_headers(self):
        self.send_header("Set-Cookie", "selftest=ok; Max-Age=86400")
        super().end_headers()

    def log_message(self, *args):
        pass


def _check_tools() -> str:
    found = []
    for name in ("yt-dlp", "ffmpeg", "ffprobe"):
        path = get_bundled_path(name) if is_frozen() else (name == "yt-dlp" or find_tool(name))
        if not path:
            raise RuntimeError(f"{name} is missing")
    for cmd in (get_ytdlp_command() + ["--version"], [find_tool("ffmpeg"), "-version"]):
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                env=child_env(), creationflags=no_window_flags())
        if result.returncode:
            raise RuntimeError(f"{cmd[0]} failed: {result.stderr[-500:]}")
        found.append(" ".join(result.stdout.split()[:3]))
    return ", ".join(found)


def _check_window() -> str:
    from gui.app import MainWindow
    from gui.widgets.video_detect_dialog import VideoDetectDialog
    window = MainWindow()
    errors = []
    window.report_callback_exception = lambda *args: errors.append(args[1])
    window.update()
    dialog = VideoDetectDialog(window, on_add_videos=lambda videos: None)
    window.update()
    dialog.destroy()
    window.destroy()
    if errors:
        raise errors[0]
    return "opened"


def _check_download(url: str, folder: Path) -> str:
    for args in (["-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p"],
                 ["-f", "lavfi", "-i", "sine=440:d=4", "-c:a", "aac"]):
        name = "video" if "-c:v" in args else "audio"
        ok, error = _run_ffmpeg([*args, "-hls_time", "1", "-hls_playlist_type", "vod", str(folder / f"{name}.m3u8")])
        if not ok:
            raise RuntimeError(f"Could not make the test stream: {error}")
    (folder / "master.m3u8").write_text(MASTER)

    downloader = VimeoDownloader(f"{url}/master.m3u8", skip_cookies=True)
    if not downloader.analyze():
        raise RuntimeError("The test stream was not recognised")
    result = downloader.execute(str(folder / "out"), filename="test", speed_limit=50)
    if not (result.ok and result.has_audio):
        raise RuntimeError(result.error or "The file has no audio")
    return f"{Path(result.path).name} has video and audio"


def _check_cancel(url: str, folder: Path) -> str:
    """Cancelling has to stop the traffic, not just what the window says."""
    (folder / "slow.m3u8").write_text("#EXTM3U\n#EXT-X-TARGETDURATION:4\n" + "".join(
        f"#EXTINF:4,\n/slow/{n}.ts\n" for n in range(20)) + "#EXT-X-ENDLIST\n")
    downloader = VimeoDownloader(f"{url}/slow.m3u8", skip_cookies=True, audio_url="unused")
    if not downloader.analyze():
        raise RuntimeError("The test stream was not recognised")
    results = []
    thread = threading.Thread(target=lambda: results.append(downloader.execute(str(folder / "cancelled"), "test")))
    thread.start()
    end = time.monotonic() + 60
    while _Handler.slow_connections < 2 and time.monotonic() < end:
        time.sleep(0.1)
    if not _Handler.slow_connections:
        downloader.cancel()
        raise RuntimeError(f"The download did not start: {results}")
    time.sleep(2)

    start = time.monotonic()
    downloader.cancel()
    while (_Handler.slow_connections or thread.is_alive()) and time.monotonic() < start + 20:
        time.sleep(0.05)
    seconds = time.monotonic() - start
    if _Handler.slow_connections or thread.is_alive():
        raise RuntimeError(f"Still downloading {seconds:.0f}s after being cancelled "
                           f"({_Handler.slow_connections} connections)")
    time.sleep(3)
    if _Handler.slow_connections:
        raise RuntimeError("The download started again after being cancelled")
    if not results[0].cancelled:
        raise RuntimeError(f"Expected a cancelled download: {results}")
    return f"all traffic stopped after {seconds:.1f}s"


def _check_detection(url: str, folder: Path) -> str:
    (folder / "page.html").write_text(PAGE)
    videos = browser_detect.BrowserDetector(headless=True).detect_videos(f"{url}/page.html")
    if [v.url for v in videos] != [f"{url}/master.m3u8"]:
        raise RuntimeError(f"Expected one video, found {videos}")
    return f"found with {browser_detect._get_real_browser_exe() or 'Playwright Chromium'}"


def _check_login() -> str:
    """The page visited by _check_detection() set a cookie. Can we get it back?"""
    jar, problem = read_with_browser()
    if not any(cookie.name == "selftest" and cookie.value == "ok" for cookie in jar or []):
        raise RuntimeError(problem or "The login profile lost its cookie")
    if sys.platform == "win32":
        return "cookie read back by the browser"

    # Quicker when it works, but macOS may want permission first
    profile = browser_detect.get_detection_profile_dir() / "Default"
    start = time.monotonic()
    jar, problem = read_with_ytdlp(f"{browser_detect.get_real_browser_name()}:{profile}")
    found = any(cookie.name == "selftest" for cookie in jar or [])
    return (f"cookie read back by the browser. Directly by yt-dlp: {'yes' if found else problem or 'no cookies'} "
            f"({time.monotonic() - start:.0f}s)")


def run(report_path: str) -> int:
    """Run every check. Returns 0 if they all passed."""
    lines = [f"{platform.platform()} {platform.machine()}, {'packaged' if is_frozen() else 'source'}"]
    failed = False

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        folder = Path(temp)
        profile = folder / "profile"
        profile.mkdir()
        (profile / ".profile-ready").touch()
        browser_detect.get_detection_profile_dir = lambda: profile  # Leave the real one alone

        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(_Handler, directory=temp))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"

        for name, check in (
            ("Bundled tools", _check_tools),
            ("Window", _check_window),
            ("Download and mux", lambda: _check_download(url, folder)),
            ("Cancel", lambda: _check_cancel(url, folder)),
            ("Detect Videos", lambda: _check_detection(url, folder)),
            ("Login profile", _check_login),
        ):
            try:
                lines.append(f"PASS  {name}: {check()}")
            except Exception:
                failed = True
                lines.append(f"FAIL  {name}\n{traceback.format_exc()}")
            Path(report_path).write_text("\n".join(lines) + "\n", encoding="utf-8")  # Keep it if we crash
        server.shutdown()

    if sys.stdout is not None:
        print("\n".join(lines))
    return int(failed)
