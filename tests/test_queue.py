"""The GUI's queue, driven without a window."""

import os
import subprocess
import sys
import threading
import time

import pytest

import core.runtime as runtime
import gui.managers.download_worker as download_worker
from core.downloader import VimeoDownloader
from core.media import DownloadResult
from gui.managers.event_processor import EventProcessor
from gui.managers.queue_manager import QueueManager
from gui.models.queue_item import QueueStatus as Status
from gui.models.settings import AppSettings


class Activity:
    """Counts how many analyses and downloads happen at once."""

    def __init__(self):
        self.lock = threading.Lock()
        self.now = {"analyse": 0, "download": 0}
        self.peak = dict(self.now)
        self.order = []

    def run(self, kind, url, seconds, cancelled):
        with self.lock:
            self.now[kind] += 1
            self.peak[kind] = max(self.peak[kind], self.now[kind])
            if kind == "download":
                self.order.append(url)
        end = time.time() + seconds
        while time.time() < end and not cancelled():
            time.sleep(0.005)
        with self.lock:
            self.now[kind] -= 1


@pytest.fixture
def activity(monkeypatch):
    activity = Activity()

    class FakeDownloader(VimeoDownloader):
        def analyze(self):
            activity.run("analyse", self.url, 0.03, lambda: self._cancelled)
            if self._cancelled:
                return False
            self.detector = type("Detector", (), {
                "source": download_worker.VideoSource.WEBPAGE, "video_id": None, "is_video_only_stream": lambda self: False})()
            self.command_builder = object()
            return "bad" not in self.url

        def execute(self, *args, **kwargs):
            activity.run("download", self.url, 0.05, lambda: self._cancelled)
            if self._cancelled:
                return DownloadResult(False, error="Cancelled", cancelled=True)
            if "fail" in self.url:
                return DownloadResult(False, error="Failed")
            return DownloadResult(True, "x.mp4", has_audio=True)

    monkeypatch.setattr(download_worker, "VimeoDownloader", FakeDownloader)
    return activity


@pytest.fixture
def queue(tmp_path):
    events = EventProcessor()
    manager = QueueManager(AppSettings(output_folder=str(tmp_path), no_cookies=True), events)

    def pump(until, timeout=15):
        end = time.time() + timeout
        while not until():
            assert time.time() < end, [i.status for i in manager.get_all_items()]
            events.process_pending()
            time.sleep(0.005)
    manager.pump = pump
    return manager


FINISHED = (Status.COMPLETED, Status.ERROR, Status.CANCELLED)


def finished(queue):
    return lambda: all(i.status in FINISHED for i in queue.get_all_items())


def test_one_download_at_a_time_in_order(queue, activity):
    urls = [f"https://example.invalid/{n}{'-fail' if n % 4 == 1 else '-bad' if n % 4 == 2 else ''}" for n in range(12)]
    queue.add_urls(urls)
    queue.start()  # Clicking Start while it's already going must not add another
    queue.pump(finished(queue))
    assert activity.peak["download"] == 1
    assert activity.peak["analyse"] <= 3
    assert sorted(activity.order) == sorted(u for u in urls if "bad" not in u)
    statuses = [i.status for i in queue.get_all_items()]
    assert statuses.count(Status.ERROR) == 6 and statuses.count(Status.COMPLETED) == 6


def test_removing_the_active_download_starts_the_next(queue, activity):
    queue.add_urls(["https://example.invalid/a", "https://example.invalid/b"])
    queue.pump(lambda: activity.now["download"])
    active = next(i for i in queue.get_all_items() if i.status == Status.DOWNLOADING)
    queue.remove_item(active.id)
    queue.pump(finished(queue))
    assert [i.status for i in queue.get_all_items()] == [Status.COMPLETED]


def test_cancel_all_then_start_again(queue, activity):
    queue.add_urls([f"https://example.invalid/{n}" for n in range(8)])
    queue.pump(lambda: activity.now["download"])
    queue.cancel_all()
    queue.pump(lambda: not queue._analyzing and not queue._downloading)
    done = len(activity.order)
    for _ in range(20):
        queue.events.process_pending()
        time.sleep(0.01)
    assert len(activity.order) == done, "nothing should start after Cancel"

    queue.start()
    queue.pump(finished(queue))
    assert {i.status for i in queue.get_all_items()} == {Status.COMPLETED}
    assert activity.peak["download"] == 1


def test_pause_finishes_current_only(queue, activity):
    queue.add_urls(["https://example.invalid/a", "https://example.invalid/b"])
    queue.pump(lambda: activity.now["download"])
    queue.pause()
    queue.pump(lambda: any(i.status == Status.COMPLETED for i in queue.get_all_items()))
    queue.pump(lambda: any(i.status == Status.READY for i in queue.get_all_items()))
    assert len(activity.order) == 1


def test_cancel_during_real_analysis_is_quick(queue, server):
    item = queue.add_url(f"{server}/slow.html")
    time.sleep(1.5)
    start = time.time()
    queue.cancel_all()
    queue.pump(lambda: item.status == Status.CANCELLED)
    assert time.time() - start < 3


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX process checks")
def test_kill_tree_stops_children():
    parent = subprocess.Popen(
        [sys.executable, "-c", "import subprocess,time;p=subprocess.Popen(['sleep','60']);"
         "print(p.pid,flush=True);time.sleep(60)"],
        stdout=subprocess.PIPE, text=True, **runtime.new_group_flags())
    child = int(parent.stdout.readline())
    runtime.kill_tree(parent)
    parent.wait(timeout=5)

    def running():
        try:
            with open(f"/proc/{child}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except FileNotFoundError:
            return False
    end = time.time() + 5
    while running() and time.time() < end:
        time.sleep(0.05)
    assert not running()


def test_same_video_from_every_page_is_downloaded_once(server, site, tmp_path, monkeypatch):
    # The page ignores the lesson in its address, but one address really is different
    (site / "lesson.html").write_text('<title>Course</title><video src="/clip.mp4"></video>')
    (site / "other.html").write_text('<title>Other</title><video src="/clip.mp4?id=2"></video>')
    events = EventProcessor()
    manager = QueueManager(AppSettings(output_folder=str(tmp_path / "out"), no_cookies=True), events)
    manager.add_urls([f"{server}/lesson.html?lesson_id=1.{n}" for n in (1, 2, 3)] + [f"{server}/other.html"])
    end = time.time() + 60
    while not finished(manager)() and time.time() < end:
        events.process_pending()
        time.sleep(0.01)
    items = manager.get_all_items()
    lessons = [i.status for i in items[:3]]
    assert lessons.count(Status.COMPLETED) == 1 and lessons.count(Status.ERROR) == 2
    assert all("Detect Videos" in i.error_message for i in items if i.status == Status.ERROR)
    assert items[3].status == Status.COMPLETED


def test_export_and_import(queue, tmp_path):
    first = queue.add_url("https://example.invalid/a.m3u8", "1.1 Tea é", "https://example.invalid/page",
                          "https://example.invalid/audio.m3u8")
    done = queue.add_url("https://example.invalid/b")
    failed = queue.add_url("https://example.invalid/bad")
    queue.pause()
    done.status, failed.status = Status.COMPLETED, Status.ERROR
    path = str(tmp_path / "queue.json")
    assert queue.export_queue(path) == (2, 1)

    other = QueueManager(AppSettings(), EventProcessor())
    other.pause()
    items, skipped = other.import_queue(path)
    assert skipped == 0 and [i.url for i in items] == [first.url, failed.url]
    assert (items[0].custom_filename, items[0].referer_url, items[0].audio_url) == (
        first.custom_filename, first.referer_url, first.audio_url)
    assert other.import_queue(path) == ([], 2)


@pytest.mark.parametrize("text", ["https://example.invalid/a", "[]", '{"videos": [{"url": "x"}]}',
                                  '{"type": "video-downloader-queue", "videos": [{"url": "x"}, {"url": 5, "filename": 2}]}'])
def test_import_refuses_other_files(queue, tmp_path, text):
    (tmp_path / "other.json").write_text(text)
    with pytest.raises(ValueError):
        queue.import_queue(str(tmp_path / "other.json"))
    assert not queue.get_all_items()
