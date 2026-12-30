"""
ffmpeg/ffprobe helpers: tool checks, download verification and muxing.
"""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from .commands import get_bundled_path

# Codecs that are safe to put in an MP4 for editing and playback software.
# Anything else (Opus, Vorbis, VP9...) is kept in MKV.
MP4_VIDEO_CODECS = {"h264", "hevc", "av1", "mpeg4"}
MP4_AUDIO_CODECS = {"aac", "mp3", "ac3", "eac3", "alac"}


@dataclass
class MediaInfo:
    """What ffprobe found in a file or stream."""
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    video_duration: Optional[float] = None
    audio_duration: Optional[float] = None
    duration: Optional[float] = None

    @property
    def has_video(self) -> bool:
        return self.video_codec is not None

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None

    @property
    def mp4_safe(self) -> bool:
        return (
            self.video_codec in MP4_VIDEO_CODECS
            and (not self.has_audio or self.audio_codec in MP4_AUDIO_CODECS)
        )


@dataclass
class DownloadResult:
    """Outcome of a download, after the file itself has been checked."""
    ok: bool
    path: Optional[str] = None
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)
    has_audio: Optional[bool] = None
    cancelled: bool = False


def no_window_flags() -> int:
    """Popen creationflags that stop a console window appearing on Windows."""
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def find_tool(name: str) -> Optional[str]:
    """Find ffmpeg or ffprobe: bundled first, then on PATH."""
    return get_bundled_path(name) or shutil.which(name)


def missing_tools() -> List[str]:
    """Names of the required media tools that cannot be found."""
    return [name for name in ("ffmpeg", "ffprobe") if not find_tool(name)]


def _to_float(value) -> Optional[float]:
    """Parse seconds ("20.04") or a timestamp ("00:00:20.04"), else None."""
    try:
        seconds = 0.0
        for part in str(value).split(":"):
            seconds = seconds * 60 + float(part)
        return seconds
    except ValueError:
        return None


def probe_media(source: str, referer: Optional[str] = None,
                timeout: int = 60) -> Optional[MediaInfo]:
    """Inspect a file or URL with ffprobe. Returns None if it can't be read."""
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None

    cmd = [ffprobe, "-v", "error", "-of", "json", "-show_streams", "-show_format"]
    if referer:
        cmd += ["-headers", f"Referer: {referer}\r\n"]
    cmd += ["-i", source]

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=no_window_flags(),
        )
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None

    info = MediaInfo(duration=_to_float(data.get("format", {}).get("duration")))
    for stream in data.get("streams", []):
        # Cover art is reported as a video stream, so ignore it
        if stream.get("disposition", {}).get("attached_pic"):
            continue
        # MKV stores per-stream durations in tags rather than the stream itself
        length = _to_float(stream.get("duration", stream.get("tags", {}).get("DURATION")))
        codec = stream.get("codec_name", "unknown")
        if stream.get("codec_type") == "video" and not info.has_video:
            info.video_codec, info.video_duration = codec, length
        elif stream.get("codec_type") == "audio" and not info.has_audio:
            info.audio_codec, info.audio_duration = codec, length
    return info


def verify_download(path: Optional[str], expected_duration: Optional[float] = None,
                    expect_audio: bool = False) -> DownloadResult:
    """
    Check that a finished download is really a complete, playable video.

    A missing or unreadable file, no video, or audio that should be there but
    isn't are errors. Things that can be legitimate are reported as warnings.
    """
    if not path or not os.path.isfile(path):
        return DownloadResult(False, path, "yt-dlp finished but the output file is missing")

    info = probe_media(path)
    if info is None:
        return DownloadResult(False, path, "The downloaded file is damaged and can't be read")
    if not info.has_video:
        return DownloadResult(False, path, "The downloaded file contains no video",
                              has_audio=info.has_audio)
    if expect_audio and not info.has_audio:
        return DownloadResult(False, path, "The audio track is missing from the finished file",
                              has_audio=False)

    result = DownloadResult(True, path, has_audio=info.has_audio)
    if not info.has_audio:
        result.warnings.append("No audio: this stream only contains video")

    def differs(a: Optional[float], b: Optional[float]) -> bool:
        return bool(a and b) and abs(a - b) > max(2.0, 0.01 * max(a, b))

    if differs(info.video_duration, info.audio_duration):
        result.warnings.append(
            f"Video ({info.video_duration:.0f}s) and audio ({info.audio_duration:.0f}s) "
            "have different lengths")
    if differs(info.duration, expected_duration):
        result.warnings.append(
            f"File is {info.duration:.0f}s long but the source says {expected_duration:.0f}s")
    return result


def unique_path(path: Path) -> Path:
    """Return path, or 'name (2).ext' and so on if it is already taken."""
    candidate, n = path, 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        n += 1
    return candidate


def _run_ffmpeg(args: List[str]) -> Tuple[bool, str]:
    """Run ffmpeg. Returns (success, last line of any error)."""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return False, "ffmpeg not found"
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=no_window_flags(),
    )
    lines = result.stderr.strip().splitlines()
    return result.returncode == 0, lines[-1] if lines else ""


def remux_to_mp4_if_safe(path: str) -> str:
    """
    Losslessly move an MKV into MP4 when its codecs suit MP4.

    HLS masters often don't declare the audio codec, so yt-dlp picks MKV even
    for ordinary H.264/AAC. Returns the path of the file to use.
    """
    source = Path(path)
    if source.suffix.lower() != ".mkv":
        return path
    info = probe_media(path)
    if not info or not info.mp4_safe:
        return path

    target = unique_path(source.with_suffix(".mp4"))
    ok, _ = _run_ffmpeg(["-i", path, "-map", "0:v:0", "-map", "0:a?", "-c", "copy",
                         "-movflags", "+faststart", str(target)])
    if not ok:
        target.unlink(missing_ok=True)
        return path
    source.unlink()
    return str(target)


def mux_streams(video: str, audio: str, target_stem: Path) -> DownloadResult:
    """
    Losslessly mux separate video and audio files, then verify the result.

    target_stem is the output path without an extension: the container is
    chosen from the codecs.
    """
    video_info, audio_info = probe_media(video), probe_media(audio)
    if not video_info or not video_info.has_video:
        return DownloadResult(False, error="The video URL did not contain any video")
    if not audio_info or not audio_info.has_audio:
        return DownloadResult(False, error="The audio URL did not contain any audio")

    combined = MediaInfo(video_codec=video_info.video_codec, audio_codec=audio_info.audio_codec)
    extension = ".mp4" if combined.mp4_safe else ".mkv"
    # Not with_suffix(): that would eat part of a name such as "Lesson 1.2"
    target = unique_path(target_stem.with_name(target_stem.name + extension))
    target.parent.mkdir(parents=True, exist_ok=True)

    args = ["-i", video, "-i", audio, "-map", "0:v:0", "-map", "1:a:0", "-c", "copy"]
    if extension == ".mp4":
        args += ["-movflags", "+faststart"]
    ok, error = _run_ffmpeg([*args, str(target)])
    if not ok:
        target.unlink(missing_ok=True)
        return DownloadResult(False, error=f"Muxing failed: {error}")
    return verify_download(str(target), expect_audio=True)
