"""
Command construction for different download methods.
"""

import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional
from .detector import VimeoType, VideoSource


def get_bundled_path(tool_name: str) -> Optional[str]:
    """
    Find bundled executable path for a tool.
    Checks for bundled versions when running as a PyInstaller exe.
    """
    # When running as bundled exe, check relative paths
    if getattr(sys, 'frozen', False):
        # Running as compiled exe
        base_path = Path(sys._MEIPASS) if hasattr(sys, '_MEIPASS') else Path(sys.executable).parent

        # Check for bundled tools
        if tool_name == "yt-dlp":
            for check_path in [
                base_path / "yt-dlp" / "yt-dlp.exe",
                base_path / "yt-dlp.exe",
            ]:
                if check_path.exists():
                    return str(check_path)
        elif tool_name in ("ffmpeg", "ffprobe"):
            for check_path in [
                base_path / "ffmpeg" / f"{tool_name}.exe",
                base_path / f"{tool_name}.exe",
            ]:
                if check_path.exists():
                    return str(check_path)

    return None


def get_ytdlp_command() -> List[str]:
    """Get the command to run yt-dlp (bundled or module)."""
    bundled = get_bundled_path("yt-dlp")
    if bundled:
        return [bundled]
    else:
        return [sys.executable, "-m", "yt_dlp"]


def get_ffmpeg_path() -> Optional[str]:
    """Get path to ffmpeg (bundled or system)."""
    bundled = get_bundled_path("ffmpeg")
    if bundled:
        return bundled
    # Fall back to system ffmpeg
    return None


# Prefixes for the machine-readable lines we ask yt-dlp to print
PROGRESS_PREFIX = "VDLPROGRESS|"
RESULT_PREFIX = "VDLRESULT|"

# format_id goes last because it is free text
PROGRESS_TEMPLATE = "download:" + PROGRESS_PREFIX + "|".join([
    "%(progress.downloaded_bytes)s",
    "%(progress.total_bytes)s",
    "%(progress.total_bytes_estimate)s",
    "%(progress.fragment_index)s",
    "%(progress.fragment_count)s",
    "%(progress._speed_str)s",
    "%(progress._eta_str)s",
    "%(info.format_id)s",
])
RESULT_TEMPLATE = "after_move:" + RESULT_PREFIX + "%(.{filepath,duration,format_id})j"

QUALITY_BEST = "best"   # Highest resolution, whatever the codec
QUALITY_H264 = "h264"   # H.264 + AAC first, for editing and media servers


def safe_filename(name: str) -> str:
    """Make a user-supplied name safe to use as a filename."""
    for old, new in (("<", ""), (">", ""), (":", "-"), ('"', "'"), ("/", "-"),
                     ("\\", "-"), ("|", "-"), ("?", ""), ("*", "")):
        name = name.replace(old, new)
    return " ".join(name.split())


class CommandBuilder:
    """Build appropriate download commands based on video type."""

    def __init__(self, video_id: str, video_hash: Optional[str],
                 video_type: VimeoType, password: Optional[str] = None,
                 cookie_string: Optional[str] = None, original_url: Optional[str] = None,
                 source: VideoSource = VideoSource.VIMEO,
                 cookies_file: Optional[str] = None,
                 referer_url: Optional[str] = None):
        self.video_id = video_id
        self.video_hash = video_hash
        self.video_type = video_type
        self.password = password
        self.cookie_string = cookie_string
        self.original_url = original_url
        self.source = source
        self.cookies_file = cookies_file  # Path to Netscape cookies file (overrides cookie_string)
        self.referer_url = referer_url    # Source page URL used as HTTP Referer

    def get_url(self) -> str:
        """Get the appropriate URL for download."""
        # Direct streams and web pages go to yt-dlp exactly as they are
        if (self.is_direct_stream() or self.source == VideoSource.WEBPAGE) and self.original_url:
            return self.original_url
        # For YouTube, use the standard watch URL
        if self.source == VideoSource.YOUTUBE:
            return f"https://www.youtube.com/watch?v={self.video_id}"
        # Embedded Vimeo videos may only play in the player, on the embedding page
        if self.referer_url:
            suffix = f"?h={self.video_hash}" if self.video_hash else ""
            return f"https://player.vimeo.com/video/{self.video_id}{suffix}"
        if self.video_hash:
            return f"https://vimeo.com/{self.video_id}/{self.video_hash}"
        return f"https://vimeo.com/{self.video_id}"

    def is_direct_stream(self) -> bool:
        """Check if this is a direct stream URL (m3u8, Kinescope, GetCourse, Skillshare, etc.)."""
        return self.source in (VideoSource.DIRECT_STREAM, VideoSource.KINESCOPE, VideoSource.GETCOURSE, VideoSource.SKILLSHARE)
    
    def access_args(self) -> List[str]:
        """Arguments needed to reach the video: ffmpeg, cookies, password and referer."""
        args = []

        # Add ffmpeg path if bundled
        ffmpeg_path = get_ffmpeg_path()
        if ffmpeg_path:
            args += ["--ffmpeg-location", ffmpeg_path]

        # Add cookies: prefer a pre-built cookies file, then fall back to browser extraction
        if self.cookies_file:
            args += ["--cookies", self.cookies_file]
        elif self.cookie_string:
            args += ["--cookies-from-browser", self.cookie_string]
        else:
            args.append("--no-cookies-from-browser")

        if self.password:
            args += ["--video-password", self.password]

        # The page the video is embedded on, or the video's own URL for Vimeo
        if self.referer_url and self.source != VideoSource.YOUTUBE:
            args += ["--referer", self.referer_url]
        elif self.source == VideoSource.VIMEO:
            args += ["--referer", self.get_url()]

        return args

    def default_basename(self) -> str:
        """A unique name for streams that have no title of their own."""
        prefix = self.source.value if self.source != VideoSource.DIRECT_STREAM else "stream"
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        # The suffix keeps downloads that start in the same second apart
        return f"{prefix}_{timestamp}_{uuid.uuid4().hex[:4]}"

    def build_ytdlp_command(self, output_path: str = ".", use_aria2: bool = False, fast: bool = False,
                            filename: str = None, quality: str = QUALITY_BEST,
                            max_height: Optional[int] = None, machine_progress: bool = True,
                            url: Optional[str] = None, audio_only: bool = False) -> List[str]:
        """
        Build yt-dlp command with appropriate flags.

        Args:
            quality: QUALITY_BEST or QUALITY_H264
            max_height: Resolution cap, such as 1080
            machine_progress: Print progress for ProgressParser instead of for people
            url: Download this instead of the detected URL (used for a separate audio stream)
            audio_only: Fetch the best audio only
        """
        cmd = get_ytdlp_command() + [
            "-N", "32" if fast else "16",  # Parallel fragments
            "--no-quiet",      # --print would otherwise hide errors and merge messages
            "--progress",      # Ensure progress bar shows
            "--newline",       # Output progress on new lines (cleaner)
            "--restrict-filenames",  # Sanitize filenames (remove special chars)
            "--replace-in-metadata", "title", r"[\n\r]", " ",  # Remove newlines from title
            "--replace-in-metadata", "title", r"\s+", " ",  # Collapse multiple spaces
            "--windows-filenames",  # Ensure Windows-safe filenames
            # A missing segment must fail the download, not leave a hole in it.
            # Wait between retries so a busy server gets a chance to recover.
            "--abort-on-unavailable-fragments",
            "--fragment-retries", "10",
            "--retry-sleep", "fragment:exp=1:5",
            "--no-playlist", "--playlist-items", "1",
            "--print", RESULT_TEMPLATE,
        ]
        if machine_progress:
            cmd += ["--progress-template", PROGRESS_TEMPLATE]

        cmd += self.access_args()

        if audio_only:
            cmd += ["-f", "ba/b"]
        else:
            # Best video + best audio, else best combined, else video on its own
            cmd += ["-f", "bv*+ba/b/bv*"]
            sort = self._format_sort(quality, max_height)
            if sort:
                cmd += ["-S", sort]
            cmd += [
                # Direct streams rarely declare their audio codec, which would push
                # them into MKV, so go straight to MP4
                "--merge-output-format", "mp4" if self.is_direct_stream() else "mp4/mkv",
                "--postprocessor-args", "Merger+ffmpeg_o:-movflags +faststart",
            ]

        # Downloader selection
        if use_aria2:
            cmd += [
                "--downloader", "aria2c",
                "--downloader-args", "aria2c:-x 16 -s 16 -k 1M"
            ]
        else:
            # Native downloader works for both regular videos and HLS streams
            # and outputs progress that the progress bar can parse
            cmd += ["--downloader", "native"]

        # Temp/part files go in a subfolder of the output folder. yt-dlp ignores
        # --paths when -o is absolute, so the folder must not be part of -o.
        cmd += ["--paths", f"home:{output_path}", "--paths", "temp:.downloading"]

        if filename:
            # % starts a yt-dlp template field, so escape it
            name = safe_filename(filename).replace("%", "%%")
        elif self.is_direct_stream():
            name = self.default_basename()
        else:
            name = "%(title)s [%(id)s]"
        cmd += ["-o", f"{name}.%(ext)s"]

        cmd.append(url or self.get_url())
        return cmd

    @staticmethod
    def _format_sort(quality: str, max_height: Optional[int]) -> str:
        """yt-dlp sort order. 'res' is the shorter side, so portrait video works too."""
        res = f"res:{max_height}" if max_height else "res"
        if quality == QUALITY_H264:
            return f"vcodec:h264,{res},fps,acodec:aac"
        # yt-dlp's own order already puts resolution first
        return res if max_height else ""

    def build_streamlink_command(self, output_path: str = ".") -> tuple:
        """Build streamlink command (alternative method)."""
        
        player_url = f"https://player.vimeo.com/video/{self.video_id}"
        output_file = f"{output_path}/vimeo_{self.video_id}.mp4"
        
        cmd = [
            "streamlink",
            "-O", player_url,
            "best",
            "--stream-segment-threads", "5"
        ]
        
        return cmd, output_file
    
    def get_command_string(self, use_streamlink: bool = False,
                          output_path: str = ".", use_aria2: bool = False, fast: bool = False, filename: str = None,
                          **options) -> str:
        """Get the full command as a string (for display/debugging)."""

        if use_streamlink:
            cmd, output = self.build_streamlink_command(output_path)
            ffmpeg_part = f"ffmpeg -i pipe:0 -c copy -movflags +faststart {output}"
            return " | ".join([" ".join(cmd), ffmpeg_part])
        else:
            cmd = self.build_ytdlp_command(output_path, use_aria2, fast, filename, **options)
            return " ".join(f'"{arg}"' if " " in arg else arg for arg in cmd)
