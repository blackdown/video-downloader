"""
Work out which videos a page plays from the network requests its browser makes.

Players fetch many files for one video: playlists for each quality, separate
audio and hundreds of segments. This keeps one entry per video. It knows nothing
about the browser itself, which is handled by browser_detect.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Dict, List, NamedTuple, Optional, Set
from urllib.parse import parse_qsl, urldefrag, urlencode, urljoin, urlsplit

from .detector import VideoSource, VimeoDetector
from .media import probe_media
from .playlist import fetch_playlist, find_master, is_master

VIDEO_EXTENSIONS = (".mp4", ".m4v", ".webm", ".mov")

# Parts of a signed URL that change each time a player asks for the same video
SIGNING_PARAMS = {
    "token", "sig", "signature", "expires", "expiry", "exp", "hdnts", "hdnea", "hmac",
    "policy", "key-pair-id", "x-amz-signature", "x-amz-date", "x-amz-credential",
    "x-amz-security-token", "x-goog-signature", "x-goog-date", "x-goog-credential",
}

HOST_LABELS = (
    ("cloudflarestream.com", "cloudflare"), ("mux.com", "mux"), ("vimeocdn.com", "vimeo"),
    ("kinescope.io", "kinescope"), ("gceuproxy.com", "getcourse"),
)


# A number at the start of a title: "1.2 Boxes", "03 - Boxes" or "4) Boxes"
LEADING_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)[.):]?[\s–-]+(?=\S)")


class Lesson(NamedTuple):
    """An entry in a course's menu."""
    position: int   # Counting from 1 down the whole menu
    title: str


@dataclass
class DetectedVideo:
    """A video found on a page, with what is needed to download it."""
    url: str
    source: str                       # Site or host, such as "vimeo" or "mux"
    kind: str                         # "HLS", "DASH", "MP4" or "embed"
    title: Optional[str] = None
    quality: Optional[str] = None     # Highest on offer, such as "1080p"
    referer: Optional[str] = None     # Page the video host expects to be asked from
    audio_url: Optional[str] = None   # Separate audio to mux in
    video_only: bool = False          # No audio could be found for it
    lesson: Optional[Lesson] = None   # Which lesson it belongs to, if the page has several

    @property
    def filename(self) -> Optional[str]:
        """Name to save as. Without a lesson name, yt-dlp knows an embed's title best."""
        return None if self.kind == "embed" and not self.lesson else self.title


def stream_key(url: str) -> str:
    """Identify a stream, ignoring the parts of its URL that only grant access."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in SIGNING_PARAMS]
    return f"{parts.netloc}{parts.path}?{urlencode(sorted(query))}"


def parse_embed(url: str) -> Optional[VimeoDetector]:
    """Details of a Vimeo or YouTube page or player, or None if it isn't one."""
    host = urlsplit(url).hostname or ""
    if not re.search(r"(^|\.)(vimeo\.com|youtube(-nocookie)?\.com|youtu\.be)$", host):
        return None
    detector = VimeoDetector(url.replace("youtube-nocookie.com", "youtube.com"))
    video_id, _ = detector.parse_url()
    if detector.source not in (VideoSource.VIMEO, VideoSource.YOUTUBE) or video_id == "videoseries":
        return None  # "videoseries" is a YouTube playlist
    return detector


def _best_height(sizes: List[tuple]) -> Optional[str]:
    # The shorter side, so portrait video is described the usual way
    return f"{max(min(int(w), int(h)) for w, h in sizes)}p" if sizes else None


def _playlist_children(text: str, base_url: str) -> List[str]:
    """Every playlist, segment and header file an HLS playlist refers to."""
    uris = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    uris += re.findall(r'URI="([^"]+)"', text)
    return [urljoin(base_url, uri) for uri in uris]


def _is_audio_only_master(text: str) -> bool:
    variants = re.findall(r"#EXT-X-STREAM-INF:(.*)", text)
    video = re.compile(r"RESOLUTION=|avc|hvc|hev|vp0?[89]|av01|dvh|mp4v", re.IGNORECASE)
    return bool(variants) and all("CODECS=" in v and not video.search(v) for v in variants)


class StreamCollector:
    """Collects a page's requests and reports each separate video once."""

    def __init__(self, on_change: Optional[Callable[[DetectedVideo], None]] = None,
                 probe: Callable = probe_media, master_finder: Callable = find_master):
        """on_change is called when a video is found, and again if its title improves."""
        self.videos: List[DetectedVideo] = []
        self.activity = 0  # Goes up whenever a video is requested, even one we have
        self._on_change = on_change
        self._probe = probe
        self._find_master = master_finder
        self._by_key: Dict[str, DetectedVideo] = {}
        self._embed_referer: Optional[str] = None  # Page that embedded the last player
        self._children: Set[str] = set()      # Parts of a video we already know about
        self._unsorted: Dict[str, DetectedVideo] = {}  # Playlists for one track or quality

    @property
    def count(self) -> int:
        """How many different videos there seem to be so far."""
        return len(self.videos) + sum(1 for key in self._unsorted if key not in self._children)

    def add_document(self, url: str, title: Optional[str] = None, lesson: Optional[Lesson] = None,
                     referer: Optional[str] = None) -> None:
        """A page or frame was opened: is it a Vimeo or YouTube video?"""
        embed = parse_embed(url)
        if not embed:
            return
        if referer:
            self._embed_referer = referer
        source = embed.source.value
        if embed.source == VideoSource.YOUTUBE:
            url = f"https://www.youtube.com/watch?v={embed.video_id}"
        self._add(f"{source}:{embed.video_id}", DetectedVideo(
            url, source, "embed", title, referer=referer, lesson=lesson))

    def add_response(self, url: str, content_type: str, resource_type: str,
                     read_body: Callable[[], Optional[str]], title: Optional[str] = None,
                     lesson: Optional[Lesson] = None, referer: Optional[str] = None,
                     frame_url: str = "") -> None:
        """
        A file was fetched: is it a video?

        Args:
            resource_type: The browser's reason for fetching it. "media" means a
                           video or audio element asked for it directly.
            lesson: The lesson that was open, if the page has a menu of them
            frame_url: The page or frame that asked for it
        """
        if not url.startswith(("http://", "https://")):
            return
        if parse_embed(frame_url):
            # Listed when it opened, but a player can also be told to change video
            self._check_embed(url, read_body, title, lesson)
            return

        path = urlsplit(url).path.lower()
        content_type = content_type.lower()
        source = next((label for host, label in HOST_LABELS if host in urlsplit(url).netloc), "generic")
        video = DetectedVideo(url, source, "HLS", title, referer=referer, lesson=lesson)
        key = stream_key(url)

        if path.endswith(".m3u8") or "mpegurl" in content_type or "/api/playlist/master/" in path:
            self._add_hls(key, video, read_body)
        elif path.endswith(".mpd") or "dash+xml" in content_type:
            self._add_dash(key, video, read_body)
        elif resource_type == "media" and key not in self._children and "mp2t" not in content_type and (
                content_type.startswith("video/")
                or (path.endswith(VIDEO_EXTENSIONS) and not content_type.startswith("audio/"))):
            video.kind = "MP4" if not path.endswith(".webm") else "WebM"
            self._add(key, video)

    def _check_embed(self, url: str, read_body, title: Optional[str], lesson: Optional[Lesson]) -> None:
        """See whether a Vimeo or YouTube player has loaded a different video."""
        vimeo = re.search(r"player\.vimeo\.com/video/(\d+)/config", url)
        if vimeo:
            video_hash = dict(parse_qsl(urlsplit(url).query)).get("h")
            self.add_document(f"https://player.vimeo.com/video/{vimeo.group(1)}"
                              + (f"?h={video_hash}" if video_hash else ""), title, lesson,
                              referer=self._embed_referer)
        elif "/youtubei/v1/player" in url:
            video = re.search(r'"videoDetails":\s*\{\s*"videoId":\s*"([\w-]{11})"', read_body() or "")
            if video:
                self.add_document(f"https://www.youtube.com/watch?v={video.group(1)}", title, lesson)

    def _add_hls(self, key: str, video: DetectedVideo, read_body) -> None:
        if key in self._by_key:
            self._add(key, video)
            return
        if key in self._unsorted:
            self.activity += 1
            self._unsorted[key].lesson = self._unsorted[key].lesson or video.lesson
            return
        text = read_body()
        if not text or "#EXTM3U" not in text[:50]:
            text = fetch_playlist(video.url, video.referer)
        if text:
            self._children.update(stream_key(u) for u in _playlist_children(text, video.url))
            if is_master(text):
                if _is_audio_only_master(text):
                    return
                video.quality = _best_height(re.findall(r"RESOLUTION=(\d+)x(\d+)", text))
                self._add(key, video)
                return
        # One quality or track. Its master may still turn up, so decide at the end.
        self._unsorted[key] = video
        if key not in self._children:
            self.activity += 1

    def _add_dash(self, key: str, video: DetectedVideo, read_body) -> None:
        text = "" if key in self._by_key else read_body() or ""
        kinds = set(re.findall(r'(?:mimeType|contentType)="(\w+)', text))
        if "audio" in kinds and "video" not in kinds:
            return
        video.kind = "DASH"
        sizes = [(w.group(1), h.group(1)) for tag in re.findall(r"<Representation[^>]*>", text)
                 if (w := re.search(r'\bwidth="(\d+)"', tag)) and (h := re.search(r'\bheight="(\d+)"', tag))]
        video.quality = _best_height(sizes)
        self._add(key, video)

    def _add(self, key: str, video: DetectedVideo) -> None:
        self.activity += 1
        known = self._by_key.get(key)
        if known:
            # Usually seen first when the page loads, then again under its own name
            if video.lesson and not known.lesson:
                self.set_lesson(known, video.lesson)
            return

        video.referer = urldefrag(video.referer).url if video.referer else None
        video.title = self._unique_title(video.lesson.title if video.lesson else video.title)
        self._by_key[key] = video
        self.videos.append(video)
        self._changed(video)

    def set_lesson(self, video: DetectedVideo, lesson: Lesson) -> None:
        """Name a video after its lesson."""
        video.lesson = lesson
        self._rename(video, lesson.title)

    def _rename(self, video: DetectedVideo, title: str) -> None:
        video.title = None
        video.title = self._unique_title(title)
        self._changed(video)

    def _number_lessons(self) -> None:
        """
        Put the lessons in order, with a number at the start of each title so that
        the files sort the same way. The site's own numbers are kept if it has them.
        """
        self.videos.sort(key=lambda v: v.lesson.position if v.lesson else 0)
        videos = [v for v in self.videos if v.lesson]
        lessons = {v.lesson for v in videos}
        numbers = [m[1] for lesson in lessons if (m := LEADING_NUMBER.match(lesson.title))]
        all_numbered = len(numbers) == len(lessons)
        if len(lessons) < 2 or (all_numbered and len(set(numbers)) == len(lessons)):
            return
        width = max(2, len(str(max(lesson.position for lesson in lessons))))
        for video in videos:
            title = video.lesson.title
            if all_numbered:
                title = LEADING_NUMBER.sub("", title)  # They start again in each chapter
            self._rename(video, f"{video.lesson.position:0{width}d} {title}")

    def _changed(self, video: DetectedVideo) -> None:
        if self._on_change:
            self._on_change(video)

    def _unique_title(self, title: Optional[str]) -> Optional[str]:
        """Titles become filenames, so number any repeats."""
        title = " ".join((title or "").split())
        if not title:
            return None
        taken = {v.title for v in self.videos}
        candidate, n = title, 2
        while candidate in taken:
            candidate, n = f"{title} ({n})", n + 1
        return candidate

    def finish(self) -> List[DetectedVideo]:
        """Sort out playlists that no master claimed, then return every video."""
        waiting = [(key, v) for key, v in self._unsorted.items() if key not in self._children]
        self._unsorted.clear()

        def inspect(entry):
            _, video = entry
            info = self._probe(video.url, video.referer, timeout=20)
            needs_audio = info is not None and info.has_video and not info.has_audio
            return info, self._find_master(video.url, video.referer) if needs_audio else None

        with ThreadPoolExecutor(max_workers=6) as pool:
            inspected = list(zip(waiting, pool.map(inspect, waiting)))

        silent, audio = [], []
        for (key, video), (info, master) in inspected:
            if master:
                video.url, key = master, stream_key(master)
            elif info and not info.has_video:
                audio.append(video)
                continue
            elif info and not info.has_audio:
                silent.append((key, video))
                continue
            self._add(key, video)  # Complete, or can't be checked so let the person decide

        for key, video in silent:
            # Only pair them up when there's no doubt that they belong together
            tracks = [a for a in audio if a.lesson == video.lesson]
            if len(tracks) == 1 and sum(1 for _, v in silent if v.lesson == video.lesson) == 1:
                video.audio_url = tracks[0].url
            else:
                video.video_only = True
            self._add(key, video)
        self._number_lessons()
        return self.videos
