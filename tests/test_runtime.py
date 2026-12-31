"""Packaged-app and macOS behaviour, simulated so it can be tested anywhere."""

import os
import sys
from pathlib import Path

import pytest

import core.auth as auth
import core.browser_detect as browser_detect
import core.runtime as runtime


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """Pretend to be a packaged app whose files are in tmp_path/bundle."""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Video Downloader"))
    return bundle


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return tmp_path / "home"


@pytest.fixture
def macos(monkeypatch, home):
    if sys.platform == "win32":
        pytest.skip("Windows paths can't stand in for macOS ones, and there is a macOS build to test those")
    monkeypatch.setattr(sys, "platform", "darwin")
    return home


def add_tool(folder, name):
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / name
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


def test_source_runs_ytdlp_module():
    assert runtime.get_ytdlp_command() == [sys.executable, "-m", "yt_dlp"]


def test_mac_bundle_layout(frozen, macos):
    expected = {name: add_tool(frozen, name) for name in ("yt-dlp", "ffmpeg", "ffprobe")}
    assert {name: runtime.find_tool(name) for name in expected} == expected
    assert runtime.get_ytdlp_command() == [expected["yt-dlp"]]


def test_windows_bundle_layout(frozen, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    ytdlp = add_tool(frozen / "yt-dlp", "yt-dlp.exe")
    ffprobe = add_tool(frozen / "ffmpeg", "ffprobe.exe")
    assert runtime.get_ytdlp_command() == [ytdlp]
    assert runtime.get_bundled_path("ffprobe") == ffprobe


def test_packaged_app_never_runs_itself_for_cookies(frozen, monkeypatch):
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        raise OSError("not really running it")
    monkeypatch.setattr(auth.subprocess, "run", run)
    auth.read_with_ytdlp("firefox")
    assert commands and commands[0][0] != sys.executable


def test_child_env_is_clean_when_packaged(frozen, monkeypatch):
    monkeypatch.setenv("_MEIPASS2", "x")
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setenv("LD_LIBRARY_PATH", str(frozen))
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/users/own")
    env = runtime.child_env()
    assert not [k for k in env if k.startswith(("_MEI", "_PYI"))]
    assert env["LD_LIBRARY_PATH"] == "/users/own"


def test_finder_launch_still_finds_homebrew(macos, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert runtime.child_env()["PATH"] == "/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin"


def test_mac_app_writes_to_library(frozen, macos):
    assert runtime.settings_path() == macos / "Library/Application Support/Video Downloader/settings.json"
    assert runtime.log_path() == macos / "Library/Logs/Video Downloader/video_dl_gui.log"
    assert runtime.log_path().parent.is_dir()
    assert runtime.default_output_folder() == macos / "Movies"


def test_source_and_windows_paths_are_unchanged(home):
    assert runtime.settings_path() == Path("settings.json")
    assert runtime.log_path() == Path("video_dl_gui.log")


def test_mac_finds_installed_browser(macos, monkeypatch):
    # /Applications can't be written to in a test, so use ~/Applications
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: False if str(self).startswith("/Applications") else exists(self))
    assert browser_detect._get_real_browser_exe() is None
    edge = add_tool(macos / "Applications/Microsoft Edge.app/Contents/MacOS", "Microsoft Edge")
    assert browser_detect._get_real_browser_exe() == edge
    assert browser_detect.get_real_browser_name() == "edge"
    chrome = add_tool(macos / "Applications/Google Chrome.app/Contents/MacOS", "Google Chrome")
    assert browser_detect._get_real_browser_exe() == chrome
    assert browser_detect.get_real_browser_name() == "chrome"


def test_mac_login_profile_location(macos):
    assert browser_detect.get_detection_profile_dir() == \
        macos / "Library/Application Support/VideoDownloader/detection-profile"


def test_gui_logging_without_stdout(tmp_path, monkeypatch):
    from gui.managers.logger import setup_logging
    monkeypatch.setattr(sys, "stdout", None)
    log = tmp_path / "app.log"
    setup_logging(str(log)).info("hello")
    assert "hello" in log.read_text()


def test_network_folders():
    mounts = [("/", "apfs"), ("/Volumes/Media Store", "smbfs"), ("/Volumes/USB", "exfat")]
    assert runtime._is_remote_mount("/Volumes/Media Store/Video", mounts)
    assert not runtime._is_remote_mount("/Volumes/USB/Video", mounts)
    assert not runtime._is_remote_mount("/Volumes/Media Store 2", mounts)


def test_this_computer_is_not_a_network_folder(tmp_path):
    assert not runtime.is_network_path(tmp_path)
    if os.name == "nt":
        assert runtime.is_network_path(r"\\nas\video")


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the macOS mount list")
def test_macos_mount_list_can_be_read():
    import re
    import subprocess
    output = subprocess.run(["/sbin/mount"], capture_output=True, text=True).stdout
    assert ("/", "apfs") in re.findall(r"^.+? on (.+) \((\w+)", output, re.MULTILINE)
