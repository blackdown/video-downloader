"""
Threaded download worker for GUI.
"""

import threading
import traceback
from typing import Optional

from core.downloader import VimeoDownloader
from core.commands import PROGRESS_PREFIX, QUALITY_BEST, QUALITY_H264
from core.detector import VideoSource
from core.media import DownloadResult
from ..models.queue_item import QueueItem, QueueStatus
from ..models.settings import AppSettings
from .event_processor import EventProcessor, EventType
from .logger import get_logger


class DownloadWorker:
    """
    Executes downloads in a separate thread with progress reporting.
    """

    def __init__(
        self,
        item: QueueItem,
        settings: AppSettings,
        event_processor: EventProcessor,
        analyze_only: bool = False,
    ):
        self.item = item
        self.settings = settings
        self.events = event_processor
        self.analyze_only = analyze_only
        self.log = get_logger()

        self._thread: Optional[threading.Thread] = None
        self._cancel_event = threading.Event()
        self._downloader: Optional[VimeoDownloader] = None  # Store for later download

    def start(self) -> None:
        """Start the download in a background thread."""
        if self._thread and self._thread.is_alive():
            self.log.warning(f"[{self.item.id}] Worker already running, ignoring start request")
            return

        mode = "analyze" if self.analyze_only else "download"
        self.log.info(f"[{self.item.id}] Starting {mode} worker for: {self.item.url[:80]}")
        self._cancel_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def cancel(self) -> None:
        """Request cancellation of the download."""
        self.log.info(f"[{self.item.id}] Cancel requested")
        self._cancel_event.set()
        if self._downloader:
            try:
                self._downloader.cancel()
            except Exception as e:
                self.log.error(f"[{self.item.id}] Error terminating process: {e}")

    def set_speed_limit(self, megabits: int) -> bool:
        """Change the limit now if possible. False if it has to wait for the next download."""
        return self._downloader is not None and self._downloader.set_speed_limit(megabits)

    def is_running(self) -> bool:
        """Check if the worker is currently running."""
        return self._thread is not None and self._thread.is_alive()

    def is_analyzed(self) -> bool:
        """True if the download can start without analysing the URL again."""
        return self._downloader is not None and self._downloader.command_builder is not None

    def _run(self) -> None:
        """Main worker thread function."""
        try:
            # Phase 1: Analysis
            self.log.info(f"[{self.item.id}] Phase 1: Analyzing URL")
            self.events.push(EventType.STATUS_CHANGE, self.item.id, QueueStatus.ANALYZING)

            if self._cancel_event.is_set():
                self._handle_cancelled()
                return

            # Create downloader and analyze
            # Use cookies based on settings - needed for webpage scraping of members-only sites
            skip_cookies = self.settings.no_cookies
            self.log.debug(f"[{self.item.id}] Creating VimeoDownloader (skip_cookies={skip_cookies})")
            self._downloader = VimeoDownloader(
                url=self.item.url,
                password=None,
                browser=self.settings.browser,
                profile=self.settings.browser_profile,
                skip_cookies=skip_cookies,
                referer_url=self.item.referer_url,
                audio_url=self.item.audio_url,
            )

            if self._cancel_event.is_set():  # Cancelled before there was a downloader to tell
                self._handle_cancelled()
                return

            self.log.debug(f"[{self.item.id}] Calling downloader.analyze()")
            if not self._downloader.analyze() and not self._cancel_event.is_set():
                self._handle_error("Failed to analyze video URL")
                return

            if self._cancel_event.is_set():
                self._handle_cancelled()
                return

            # Extract info from analyzer
            self.item.page_video = self._downloader.page_video
            detector = self._downloader.detector
            if detector:
                self.item.platform = detector.source.value
                self.item.is_video_only = detector.is_video_only_stream()
                self.log.info(f"[{self.item.id}] Detected platform: {self.item.platform}, video_only: {self.item.is_video_only}")

                # Try to get title (for Vimeo/YouTube)
                if detector.video_id and detector.source in (VideoSource.VIMEO, VideoSource.YOUTUBE):
                    self.item.title = f"Video {detector.video_id}"
                elif self._downloader.title:
                    self.item.title = self._downloader.title

            self.events.push(EventType.ANALYSIS_COMPLETE, self.item.id, {
                "platform": self.item.platform,
                "is_video_only": self.item.is_video_only,
                "title": self.item.title,
            })

            # If analyze_only, stop here and set status to READY
            if self.analyze_only:
                self.log.info(f"[{self.item.id}] Analysis complete (analyze_only mode)")
                self.events.push(EventType.STATUS_CHANGE, self.item.id, QueueStatus.READY)
                return

            if self._cancel_event.is_set():
                self._handle_cancelled()
                return

            # Phase 2: Download
            self._run_download()

        except Exception as e:
            error_msg = f"{type(e).__name__}: {str(e)}"
            self.log.error(f"[{self.item.id}] Exception in worker: {error_msg}")
            self.log.debug(f"[{self.item.id}] Traceback:\n{traceback.format_exc()}")
            self._handle_error(error_msg)

    def _run_download(self) -> None:
        """Run the download phase (can be called separately for READY items)."""
        self.log.info(f"[{self.item.id}] Phase 2: Starting download")
        self.events.push(EventType.STATUS_CHANGE, self.item.id, QueueStatus.DOWNLOADING)

        result = self._execute_download(self._downloader)

        if result.cancelled or self._cancel_event.is_set():
            self._handle_cancelled()
            return

        if result.ok:
            self.log.info(f"[{self.item.id}] Download completed and checked: {result.path}")
            for warning in result.warnings:
                self.log.warning(f"[{self.item.id}] {warning}")
            self.events.push(EventType.DOWNLOAD_COMPLETE, self.item.id, {
                "path": result.path,
                "warning": "; ".join(result.warnings) or None,
                "has_audio": result.has_audio,
            })
        else:
            self._handle_error(result.error or "Download failed")

    def start_download(self) -> None:
        """Start just the download phase for an already-analyzed item."""
        if self._thread:
            # The last thing the previous phase does is report that it's done,
            # so its thread may still be finishing
            self._thread.join(timeout=5)

        if not self.is_analyzed() or self.is_running():
            self._handle_error("The download could not be started")
            return

        self.log.info(f"[{self.item.id}] Starting download for analyzed item")
        self._cancel_event.clear()
        self._downloader.reset_cancel()
        self._thread = threading.Thread(target=self._run_download_thread, daemon=True)
        self._thread.start()

    def _run_download_thread(self) -> None:
        """Thread entry point for start_download()."""
        try:
            self._run_download()
        except Exception as e:
            self.log.debug(f"[{self.item.id}] Traceback:\n{traceback.format_exc()}")
            self._handle_error(f"{type(e).__name__}: {e}")

    def _execute_download(self, downloader: VimeoDownloader) -> DownloadResult:
        """Execute the actual download with progress tracking."""
        if not downloader.command_builder:
            return DownloadResult(False, error="The video has not been analysed")

        def on_progress(percent: float, speed: str, eta: str, status: str) -> None:
            if not self._cancel_event.is_set():
                self.events.push(EventType.PROGRESS_UPDATE, self.item.id, {
                    "percent": percent,
                    "speed": speed,
                    "eta": eta,
                    "status": status,
                })

        def on_line(line: str) -> None:
            if line.startswith("ERROR:"):
                self.log.error(f"[{self.item.id}] yt-dlp: {line}")
            elif line.startswith("WARNING:"):
                self.log.warning(f"[{self.item.id}] yt-dlp: {line}")
            elif not line.startswith(PROGRESS_PREFIX):
                self.log.debug(f"[{self.item.id}] yt-dlp: {line}")

        return downloader.execute(
            output_path=self.settings.output_folder,
            filename=self.item.custom_filename,
            use_aria2=self.settings.use_aria2,
            fast=self.settings.fast_mode,
            quality=QUALITY_H264 if self.settings.prefer_h264 else QUALITY_BEST,
            speed_limit=self.settings.speed_limit or None,
            max_height=1080 if self.settings.quality_cap_1080p else None,
            on_progress=on_progress,
            on_line=on_line,
        )

    def _handle_error(self, message: str) -> None:
        """Handle download error."""
        self.log.error(f"[{self.item.id}] Error: {message}")
        self.item.error_message = message
        self.events.push(EventType.DOWNLOAD_ERROR, self.item.id, message)

    def _handle_cancelled(self) -> None:
        """Handle cancellation."""
        self.log.info(f"[{self.item.id}] Download cancelled")
        self.events.push(EventType.STATUS_CHANGE, self.item.id, QueueStatus.CANCELLED)
