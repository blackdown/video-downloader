"""
Queue item dataclass for tracking download status.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
import uuid


class QueueStatus(Enum):
    """Status of a queue item."""
    PENDING = "pending"
    ANALYZING = "analyzing"
    READY = "ready"  # Analyzed and ready to download
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    ERROR = "error"
    CANCELLED = "cancelled"
    PAUSED = "paused"


@dataclass
class QueueItem:
    """Represents a single item in the download queue."""

    url: str
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    status: QueueStatus = QueueStatus.PENDING
    title: Optional[str] = None
    platform: Optional[str] = None  # YT, VM, KS, etc.
    progress: float = 0.0
    speed: str = ""
    eta: str = ""
    error_message: Optional[str] = None
    is_video_only: bool = False
    output_path: Optional[str] = None
    custom_filename: Optional[str] = None  # User-specified filename (without extension)
    referer_url: Optional[str] = None  # Source page URL used as HTTP Referer
    audio_url: Optional[str] = None  # Separate audio stream to mux with the video
    page_video: Optional[str] = None  # Identifies the video found on a page
    warning: Optional[str] = None  # Something to check about a completed download

    def get_platform_short(self) -> str:
        """Get short platform identifier for display."""
        platform_map = {
            "youtube": "YT",
            "vimeo": "VM",
            "kinescope": "KS",
            "getcourse": "GC",
            "skillshare": "CF",  # Cloudflare Stream
            "direct_stream": "M3U8",
            "webpage": "WEB",
        }
        if self.platform:
            return platform_map.get(self.platform.lower(), "??")
        return "??"

    def get_status_display(self) -> str:
        """Get human-readable status string."""
        status_map = {
            QueueStatus.PENDING: "Waiting",
            QueueStatus.ANALYZING: "Analyzing...",
            QueueStatus.READY: "Ready",
            QueueStatus.DOWNLOADING: "Downloading",
            QueueStatus.COMPLETED: "Completed",
            QueueStatus.ERROR: "Error",
            QueueStatus.CANCELLED: "Cancelled",
            QueueStatus.PAUSED: "Paused",
        }
        return status_map.get(self.status, "Unknown")

    def get_display_title(self, max_length: int = 40) -> str:
        """Get title for display, truncated if needed."""
        title = self.title or self.custom_filename or self.url
        if len(title) > max_length:
            return title[:max_length - 3] + "..."
        return title
