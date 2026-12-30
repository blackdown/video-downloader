"""
Queue state management for the GUI.
"""

from typing import Callable, Dict, List, Optional, Set
from pathlib import Path

from ..models.queue_item import QueueItem, QueueStatus
from ..models.settings import AppSettings
from .download_worker import DownloadWorker
from .event_processor import EventProcessor, EventType, GUIEvent


class QueueManager:
    """
    Manages the download queue state and orchestrates workers.
    """

    def __init__(self, settings: AppSettings, event_processor: EventProcessor):
        self.settings = settings
        self.events = event_processor

        self._items: Dict[str, QueueItem] = {}
        self._workers: Dict[str, DownloadWorker] = {}
        self._order: List[str] = []  # Maintains insertion order

        self._is_running = True  # Auto-start downloads when items are added
        self._max_concurrent = 1  # Download one at a time for now
        self._max_analyzing = 3  # Each analysis can run its own yt-dlp

        # Items holding a slot. Kept here rather than worked out from their
        # status, which only changes once the worker's events are processed.
        self._downloading: Set[str] = set()
        self._analyzing: Set[str] = set()

        # Register event handlers
        self.events.register_handler(EventType.STATUS_CHANGE, self._on_status_change)
        self.events.register_handler(EventType.PROGRESS_UPDATE, self._on_progress_update)
        self.events.register_handler(EventType.ANALYSIS_COMPLETE, self._on_analysis_complete)
        self.events.register_handler(EventType.DOWNLOAD_COMPLETE, self._on_download_complete)
        self.events.register_handler(EventType.DOWNLOAD_ERROR, self._on_download_error)

        # Callbacks for UI updates
        self._on_item_updated: Optional[Callable[[QueueItem], None]] = None

    def set_item_updated_callback(self, callback: Callable[[QueueItem], None]) -> None:
        """Set callback to be called when an item is updated."""
        self._on_item_updated = callback

    def add_url(self, url: str, filename: Optional[str] = None, referer: Optional[str] = None,
                audio_url: Optional[str] = None) -> QueueItem:
        """Add a URL to the queue and start analyzing it."""
        url = url.strip()
        if not url:
            raise ValueError("URL cannot be empty")

        # Clean up filename (strip whitespace, remove extension if provided)
        if filename:
            filename = filename.strip()
            # Remove common video extensions if user included them
            for ext in (".mp4", ".mkv", ".webm", ".avi", ".mov"):
                if filename.lower().endswith(ext):
                    filename = filename[:-len(ext)]
            filename = filename if filename else None

        item = QueueItem(url=url, custom_filename=filename, referer_url=referer or None,
                         audio_url=audio_url or None)
        self._items[item.id] = item
        self._order.append(item.id)

        self._start_next_analyses()

        return item

    def add_urls(self, urls: List[str]) -> List[QueueItem]:
        """Add multiple URLs to the queue."""
        items = []
        for url in urls:
            url = url.strip()
            if url and not url.startswith("#"):
                items.append(self.add_url(url))
        return items

    def load_batch_file(self, path: str) -> List[QueueItem]:
        """Load URLs from a batch file."""
        file_path = Path(path)
        if not file_path.exists():
            raise FileNotFoundError(f"Batch file not found: {path}")

        with open(file_path, "r", encoding="utf-8") as f:
            urls = [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]

        return self.add_urls(urls)

    def remove_item(self, item_id: str) -> None:
        """Remove an item from the queue."""
        if item_id in self._workers:
            self._workers[item_id].cancel()
            del self._workers[item_id]

        if item_id in self._items:
            del self._items[item_id]

        if item_id in self._order:
            self._order.remove(item_id)

        # Its events will be ignored from now on, so free its slot here
        self._release(item_id)
        self._start_next()

    def get_item(self, item_id: str) -> Optional[QueueItem]:
        """Get an item by ID."""
        return self._items.get(item_id)

    def get_all_items(self) -> List[QueueItem]:
        """Get all items in order."""
        return [self._items[id] for id in self._order if id in self._items]

    def start(self) -> None:
        """Start downloading READY and CANCELLED items in the queue."""
        self._is_running = True

        # Put cancelled items back in the queue
        for item in self._items.values():
            if item.status == QueueStatus.CANCELLED:
                worker = self._workers.get(item.id)
                analyzed = worker is not None and worker.is_analyzed()
                item.status = QueueStatus.READY if analyzed else QueueStatus.PENDING
                item.progress = 0.0
                self._notify_item_updated(item)

        self._start_next()

    def pause(self) -> None:
        """Pause queue processing (finish current downloads but don't start new ones)."""
        self._is_running = False

    def cancel_all(self) -> None:
        """Cancel everything being downloaded, analysed or waiting to be analysed."""
        self._is_running = False
        for item_id in self._downloading | self._analyzing:
            self._workers[item_id].cancel()
        for item in self._items.values():
            if item.status == QueueStatus.PENDING and item.id not in self._analyzing:
                item.status = QueueStatus.CANCELLED
                self._notify_item_updated(item)

    def clear_completed(self) -> None:
        """Remove completed and error items from the queue."""
        to_remove = [
            item_id for item_id, item in self._items.items()
            if item.status in (QueueStatus.COMPLETED, QueueStatus.ERROR, QueueStatus.CANCELLED)
        ]
        for item_id in to_remove:
            self.remove_item(item_id)

    def get_stats(self) -> dict:
        """Get queue statistics."""
        statuses = [item.status for item in self._items.values()]
        return {
            "total": len(self._items),
            "pending": statuses.count(QueueStatus.PENDING),
            "analyzing": statuses.count(QueueStatus.ANALYZING),
            "ready": statuses.count(QueueStatus.READY),
            "downloading": statuses.count(QueueStatus.DOWNLOADING),
            "completed": statuses.count(QueueStatus.COMPLETED),
            "error": statuses.count(QueueStatus.ERROR),
        }

    def _release(self, item_id: str) -> None:
        """Free any slot this item holds."""
        self._downloading.discard(item_id)
        self._analyzing.discard(item_id)

    def _start_next(self) -> None:
        """Fill any free slots."""
        self._start_next_analyses()
        self._start_next_downloads()

    def _start_next_analyses(self) -> None:
        """Start analysing waiting URLs (without downloading) if there is room."""
        for item in self.get_all_items():
            if len(self._analyzing) >= self._max_analyzing:
                break
            if item.status == QueueStatus.PENDING and item.id not in self._analyzing:
                self._analyzing.add(item.id)
                worker = DownloadWorker(item, self.settings, self.events, analyze_only=True)
                self._workers[item.id] = worker
                worker.start()

    def _start_next_downloads(self) -> None:
        """Start the next READY downloads if there is room."""
        if not self._is_running:
            return
        for item in self.get_all_items():
            if len(self._downloading) >= self._max_concurrent:
                break
            if item.status == QueueStatus.READY:
                self._downloading.add(item.id)
                item.status = QueueStatus.DOWNLOADING
                self._workers[item.id].start_download()

    def _notify_item_updated(self, item: QueueItem) -> None:
        """Notify UI of item update."""
        if self._on_item_updated:
            self._on_item_updated(item)

    def _is_repeat(self, item: QueueItem) -> bool:
        """
        Whether a different page has already given this video.

        Some course sites send the same page for every lesson and only change the
        video once it's running in a browser.
        """
        return item.page_video is not None and any(
            other.page_video == item.page_video and other.url != item.url
            and other.status in (QueueStatus.READY, QueueStatus.DOWNLOADING, QueueStatus.COMPLETED)
            for other in self._items.values() if other is not item)

    # Event handlers
    def _on_status_change(self, event: GUIEvent) -> None:
        """Handle status change event."""
        item = self._items.get(event.item_id)
        if item:
            item.status = event.data
            if item.status == QueueStatus.READY and self._is_repeat(item):
                item.status = QueueStatus.ERROR
                item.error_message = ("This page gave the same video as another address in the queue. "
                                      "Use Detect Videos for this site")
            self._notify_item_updated(item)

            # Finished with this phase, so something else can start
            if event.data in (QueueStatus.READY, QueueStatus.CANCELLED):  # READY includes repeats
                self._release(item.id)
                self._start_next()

    def _on_progress_update(self, event: GUIEvent) -> None:
        """Handle progress update event."""
        item = self._items.get(event.item_id)
        if item and isinstance(event.data, dict):
            item.progress = event.data.get("percent", 0)
            item.speed = event.data.get("speed", "")
            item.eta = event.data.get("eta", "")
            self._notify_item_updated(item)

    def _on_analysis_complete(self, event: GUIEvent) -> None:
        """Handle analysis complete event."""
        item = self._items.get(event.item_id)
        if item and isinstance(event.data, dict):
            item.platform = event.data.get("platform")
            item.is_video_only = event.data.get("is_video_only", False)
            if event.data.get("title"):
                item.title = event.data["title"]
            self._notify_item_updated(item)

    def _on_download_complete(self, event: GUIEvent) -> None:
        """Handle download complete event."""
        item = self._items.get(event.item_id)
        if item:
            item.status = QueueStatus.COMPLETED
            item.progress = 100.0
            if isinstance(event.data, dict):
                item.output_path = event.data.get("path")
                item.warning = event.data.get("warning")
                item.is_video_only = event.data.get("has_audio") is False
            self._notify_item_updated(item)
            self._release(item.id)
            self._start_next()

    def _on_download_error(self, event: GUIEvent) -> None:
        """Handle download error event."""
        item = self._items.get(event.item_id)
        if item:
            item.status = QueueStatus.ERROR
            item.error_message = str(event.data) if event.data else "Unknown error"
            self._notify_item_updated(item)
            self._release(item.id)
            self._start_next()
