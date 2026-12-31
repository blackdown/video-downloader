"""End to end downloads from the local test server."""

import os
import re
import threading
import time
from pathlib import Path

import pytest

import core.downloader as downloader
import core.media as media
from core.commands import CommandBuilder
from core.downloader import VimeoDownloader


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch):
    """Keep every real flag, but don't sit through ten retries for a 404."""
    real = CommandBuilder.build_ytdlp_command

    def build(self, *args, **kwargs):
        cmd = real(self, *args, **kwargs)
        cmd[cmd.index("--fragment-retries") + 1] = "1"
        return cmd
    monkeypatch.setattr(CommandBuilder, "build_ytdlp_command", build)


def fetch(url, out, filename="clip", audio_url=None, **options):
    d = VimeoDownloader(url, skip_cookies=True, audio_url=audio_url)
    assert d.analyze()
    return d.execute(output_path=str(out), filename=filename, **options)


def files(folder):
    return sorted(p.name for p in Path(folder).iterdir() if p.is_file())


def test_master_is_muxed_and_checked(server, tmp_path):
    seen = []
    result = fetch(f"{server}/master.m3u8", tmp_path, "Take 100% 1.2",
                   on_progress=lambda percent, *rest: seen.append(percent))
    assert result.ok, result.error
    assert result.warnings == []
    assert files(tmp_path) == ["Take 100% 1.2.mp4"]
    assert result.path == str(tmp_path / "Take 100% 1.2.mp4")
    info = media.probe_media(result.path)
    assert (info.video_codec, info.audio_codec) == ("h264", "aac")
    # Progress covers both streams without running backwards
    assert seen == sorted(seen) and seen[-1] == 100


def test_missing_segment_fails(server, tmp_path):
    result = fetch(f"{server}/broken.m3u8", tmp_path)
    assert not result.ok
    assert "404" in result.error and "fragment" in result.error
    assert files(tmp_path) == []


def test_missing_ffmpeg_fails_before_downloading(server, tmp_path, monkeypatch):
    monkeypatch.setattr(media, "find_tool", lambda name: None)
    result = fetch(f"{server}/master.m3u8", tmp_path)
    assert not result.ok
    assert "ffmpeg" in result.error
    assert files(tmp_path) == []


def test_height_cap_applies_to_direct_streams(server, tmp_path):
    result = fetch(f"{server}/master.m3u8", tmp_path, max_height=180)
    assert result.ok, result.error
    out = media.subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=height",
         "-of", "csv=p=0", result.path], capture_output=True, text=True).stdout
    assert out.strip() == "180"


def test_video_only_link_uses_its_master(server, tmp_path):
    result = fetch(f"{server}/v180/index.m3u8", tmp_path)
    assert result.ok, result.error
    assert result.has_audio


def test_video_only_link_without_master_warns(server, tmp_path):
    result = fetch(f"{server}/orphan/deep/video/index.m3u8", tmp_path)
    assert result.ok, result.error
    assert any("No audio" in w for w in result.warnings)


def test_rendition_with_sound_is_left_alone(server, tmp_path):
    d = VimeoDownloader(f"{server}/muxed/index.m3u8", skip_cookies=True)
    assert d.analyze()
    assert d.url.endswith("/muxed/index.m3u8")
    result = d.execute(output_path=str(tmp_path), filename="clip")
    assert result.ok and result.has_audio and not result.warnings


@pytest.mark.parametrize("audio, name", [
    ("audio/index.m3u8", "Lesson 1.2.mp4"),
    ("audio.webm", "Lesson 1.2.mkv"),  # Opus doesn't belong in MP4
])
def test_separate_audio_url(server, tmp_path, audio, name):
    result = fetch(f"{server}/orphan/deep/video/index.m3u8", tmp_path, "Lesson 1.2",
                   audio_url=f"{server}/{audio}")
    assert result.ok, result.error
    assert files(tmp_path) == [name]
    assert result.has_audio and not result.warnings
    assert list((tmp_path / ".downloading").iterdir()) == []


def test_separate_audio_url_without_audio(server, tmp_path):
    result = fetch(f"{server}/v180/index.m3u8", tmp_path, audio_url=f"{server}/v360/index.m3u8")
    assert not result.ok
    assert files(tmp_path) == []


def test_page_with_separate_audio_and_video(server, tmp_path):
    result = fetch(f"{server}/page.html", tmp_path, filename=None)
    assert result.ok, result.error
    assert result.has_audio
    assert re.match(r"Lesson_page.*\.mp4$", files(tmp_path)[0])


def test_unknown_page_is_rejected(server):
    assert not VimeoDownloader(f"{server}/audio/", skip_cookies=True).analyze()


def test_cancel(server, tmp_path):
    d = VimeoDownloader(f"{server}/master.m3u8", skip_cookies=True)
    assert d.analyze()
    result = d.execute(output_path=str(tmp_path), filename="clip", on_line=lambda line: d.cancel())
    assert result.cancelled and not result.ok
    d.reset_cancel()
    assert d.execute(output_path=str(tmp_path), filename="clip").ok


def test_command_line_exit_codes(server, tmp_path):
    from click.testing import CliRunner
    from video_dl import main
    good = CliRunner().invoke(main, [f"{server}/master.m3u8", "--no-cookies", "-o", str(tmp_path), "-n", "a"])
    assert good.exit_code == 0, good.output
    bad = CliRunner().invoke(main, [f"{server}/broken.m3u8", "--no-cookies", "-o", str(tmp_path), "-n", "b",
                                    "--no-progress"])
    assert bad.exit_code == 1


def test_gui_queue_reports_checked_result(server, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # The GUI log is written to the current folder
    from gui.managers.event_processor import EventProcessor
    from gui.managers.queue_manager import QueueManager
    from gui.models.queue_item import QueueStatus
    from gui.models.settings import AppSettings

    out = tmp_path / "out"
    events = EventProcessor()
    queue = QueueManager(AppSettings(output_folder=str(out), no_cookies=True), events)
    good = queue.add_url(f"{server}/master.m3u8")
    silent = queue.add_url(f"{server}/orphan/deep/video/index.m3u8")
    broken = queue.add_url(f"{server}/broken.m3u8")
    items, done = (good, silent, broken), (QueueStatus.COMPLETED, QueueStatus.ERROR)
    for _ in range(600):
        events.process_pending()
        if all(i.status in done for i in items):
            break
        threading.Event().wait(0.1)

    assert good.status == QueueStatus.COMPLETED and good.output_path and not good.warning
    assert silent.status == QueueStatus.COMPLETED and "No audio" in silent.warning and silent.is_video_only
    assert broken.status == QueueStatus.ERROR and "fragment" in broken.error_message
    assert len(files(out)) == 2


@pytest.mark.parametrize("separate", [False, True])
def test_network_folder_only_gets_the_finished_file(server, tmp_path, monkeypatch, separate):
    share, local = tmp_path / "share", tmp_path / "local"
    share.mkdir()
    local.mkdir()
    monkeypatch.setattr(downloader, "is_network_path", lambda path: True)
    monkeypatch.setattr(downloader, "local_temp_folder", lambda: local)
    if separate:
        result = fetch(f"{server}/orphan/deep/video/index.m3u8", share, "Lesson 1.2", audio_url=f"{server}/audio/index.m3u8")
    else:
        result = fetch(f"{server}/master.m3u8", share, "Lesson 1.2")
    assert result.ok and result.has_audio, result.error
    assert result.path == str(share / "Lesson 1.2.mp4")
    assert [p.name for p in share.iterdir()] == ["Lesson 1.2.mp4"] and not list(local.iterdir())


def test_speed_limit_is_kept(server, tmp_path):
    size = fetch(f"{server}/clip.mp4", tmp_path, "free").path
    size = os.path.getsize(size)
    start = time.time()
    # Slow enough to take about three seconds
    assert fetch(f"{server}/master.m3u8", tmp_path, "limited", speed_limit=size * 8 / 3 / 1_000_000).ok
    assert time.time() - start > 2.5
