"""
HLS playlist inspection: find the master playlist behind a video-only stream.
"""

import re
from typing import List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MASTER_NAMES = ("master.m3u8", "playlist.m3u8", "index.m3u8")


def fetch_playlist(url: str, referer: Optional[str] = None) -> Optional[str]:
    """Fetch an HLS playlist. Returns None if it isn't one or can't be read."""
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    try:
        response = requests.get(url, headers=headers, timeout=10)
    except requests.RequestException:
        return None
    if response.status_code != 200 or not response.text.lstrip("\ufeff \r\n").startswith("#EXTM3U"):
        return None
    return response.text


def is_master(text: str) -> bool:
    """True if this playlist lists other playlists rather than media segments."""
    return "#EXT-X-STREAM-INF" in text


def variant_urls(text: str, base_url: str) -> List[str]:
    """Absolute URLs of the video variants in a master playlist."""
    urls, expect_uri = [], False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-STREAM-INF"):
            expect_uri = True
        elif expect_uri and line and not line.startswith("#"):
            urls.append(urljoin(base_url, line))
            expect_uri = False
    return urls


def master_candidates(url: str) -> List[str]:
    """Likely master playlist URLs for a rendition, all on the same host."""
    parts = urlsplit(url)
    candidates = []

    # Kinescope style: the same address without the track selection
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k not in ("type", "quality")]
    candidates.append(urlunsplit(parts._replace(query=urlencode(query))))

    # Usual layout: the master sits beside the rendition or one folder up
    folder = parts.path.rsplit("/", 1)[0]
    for directory in dict.fromkeys((folder, folder.rsplit("/", 1)[0])):
        for name in MASTER_NAMES:
            candidates.append(urlunsplit(parts._replace(path=f"{directory}/{name}")))

    return [c for c in dict.fromkeys(candidates) if c != url]


def find_master(url: str, referer: Optional[str] = None) -> Optional[str]:
    """
    Find the master playlist a video-only rendition belongs to.

    A candidate only counts if it lists this very rendition, so this can't
    pick up a different video by accident.
    """
    wanted = urlsplit(url).path
    for candidate in master_candidates(url):
        text = fetch_playlist(candidate, referer)
        if text and is_master(text) and re.search(r"#EXT-X-MEDIA:.*TYPE=AUDIO", text):
            if any(urlsplit(v).path == wanted for v in variant_urls(text, candidate)):
                return candidate
    return None
