"""
Download orchestration and execution.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from contextlib import nullcontext
from typing import Callable, List, Optional
from rich.console import Console
from rich.progress import Progress, BarColumn, TextColumn, TaskProgressColumn
from .detector import VimeoDetector, VimeoType, VideoSource, WebpageScraper
from .auth import CookieAccess, CookieManager
from .commands import (
    CommandBuilder, PROGRESS_PREFIX, QUALITY_BEST, RESULT_PREFIX, safe_filename,
)
from .media import (
    DownloadResult, missing_tools, mux_streams, probe_media, remux_to_mp4_if_safe,
    verify_download, unique_path,
)
from .playlist import fetch_playlist, find_master, is_master
from .throttle import SpeedLimiter, can_throttle
from .stream_detect import stream_key
from .runtime import (
    child_env, get_ytdlp_command, is_network_path, kill_tree, local_temp_folder, new_group_flags, no_window_flags,
)


# Errors that logging in might fix
LOGIN_ERROR = re.compile(r"\b(401|403|log ?in|logged|sign in|cookies|private|members?|subscri)", re.IGNORECASE)


class _NullConsole:
    """Stands in for rich's Console in windowed apps, where there is no terminal."""

    def print(self, *args, **kwargs):
        pass


# Packaged GUI builds have no stdout, and rich loads modules with names that
# PyInstaller struggles to bundle as soon as it prints something
console = Console() if sys.stdout is not None else _NullConsole()


def format_speed(bytes_per_second: float) -> str:
    """Speed in Mbit/s, the unit broadband is sold and measured in."""
    megabits = bytes_per_second * 8 / 1_000_000
    return f"{megabits:.0f} Mbit/s" if megabits >= 10 else f"{megabits:.1f} Mbit/s"


class ProgressParser:
    """Parse yt-dlp output: progress, the finished file and any errors."""

    # yt-dlp's own progress lines, used when it isn't given our template (aria2c, --no-progress):
    # [download]  45.2% of ~ 100.00MiB at    5.00MiB/s ETA 00:10 (frag 9/20)
    PROGRESS_PATTERN = re.compile(
        r'\[download\]\s+(\d+\.?\d*)%'
        r'(?:\s+of\s+~?\s*[\d.]+\s*\w+)?'
        r'(?:\s+at\s+([\d.]+\s*\w+/s))?'
        r'(?:\s+ETA\s+(\d[\d:]+))?'
    )
    DESTINATION_PATTERN = re.compile(r'\[download\]\s+Destination:\s+(.+)')
    # [info] ID: Downloading 1 format(s): 1080+audio
    FORMATS_PATTERN = re.compile(r'\[info\].*Downloading \d+ format\(s\): (\S+)')
    MERGE_PATTERN = re.compile(r'\[Merger\]|Merging formats')

    # Share of the bar given to the first stream when audio follows separately.
    # Video is nearly always the first and by far the larger of the two.
    FIRST_STREAM_SHARE = 90.0

    def __init__(self, progress_callback=None):
        """
        Initialize the progress parser.

        Args:
            progress_callback: Optional callable(percent, speed, eta, status) for GUI updates
        """
        self.speed = ""
        self.eta = ""
        self.percent = 0.0
        self.status = "Starting..."
        self.errors: List[str] = []
        self.file_info: Optional[dict] = None  # Filled in once the file is in place
        self._error_continues = False
        self._stream_count = 1
        self._stream_index = -1
        self._progress_callback = progress_callback

    @property
    def error(self) -> Optional[str]:
        """The first error (the cause) and the last (what it stopped), if any."""
        # yt-dlp can tag its own cleanup failures onto the end
        errors = [e for e in self.errors if e != "write to closed file"]
        return ". ".join(dict.fromkeys((errors[0], errors[-1]))) if errors else None

    def parse_line(self, line: str) -> bool:
        """Parse a line of yt-dlp output. Returns True if progress was updated."""
        line = line.strip()
        if not line:
            return False

        if line.startswith(PROGRESS_PREFIX):
            updated = self._parse_template(line[len(PROGRESS_PREFIX):])
        elif line.startswith(RESULT_PREFIX):
            try:
                self.file_info = json.loads(line[len(RESULT_PREFIX):])
            except ValueError:
                pass
            return False
        elif line.startswith("ERROR:") or self._error_continues:
            # yt-dlp can put a carriage return after "ERROR:", which splits the line
            message = line[len("ERROR:"):].strip() if line.startswith("ERROR:") else line
            self._error_continues = not message
            if message:
                self.errors.append(message.replace("[download] ", ""))
            return False
        else:
            updated = self._parse_native(line)

        if updated and self._progress_callback:
            try:
                self._progress_callback(self.percent, self.speed, self.eta, self.status)
            except Exception:
                pass  # Don't let callback errors break parsing

        return updated

    def _parse_template(self, text: str) -> bool:
        """Parse a line produced by PROGRESS_TEMPLATE."""
        fields = text.split("|", 7)
        if len(fields) != 8:
            return False

        def number(value: str) -> float:
            try:
                return float(value)
            except ValueError:
                return 0.0  # "NA" when yt-dlp doesn't know

        done, total, estimate, fragment, fragments = (number(f) for f in fields[:5])
        speed, eta = number(fields[5]), fields[6].strip()

        if total:
            percent = done / total * 100
        elif fragments:
            percent = fragment / fragments * 100
        elif estimate:
            percent = done / estimate * 100
        else:
            percent = 0.0

        self.speed = format_speed(speed) if speed else ""
        self.eta = eta if eta[:1].isdigit() else ""
        self._set_percent(percent)
        return True

    def _parse_native(self, line: str) -> bool:
        """Parse yt-dlp's normal output."""
        formats = self.FORMATS_PATTERN.search(line)
        if formats:
            self._stream_count = formats.group(1).count("+") + 1
            return False

        if self.DESTINATION_PATTERN.search(line):
            self._stream_index += 1
            self.status = "Downloading"
            return False

        match = self.PROGRESS_PATTERN.search(line)
        if match:
            self.speed = match.group(2) or ""
            self.eta = match.group(3) or ""
            self._set_percent(float(match.group(1)))
            return True

        if self.MERGE_PATTERN.search(line):
            self.percent, self.speed, self.eta = 100.0, "", ""
            self.status = "Merging audio and video..."
            return True

        return False

    def _set_percent(self, percent: float) -> None:
        """Turn one stream's percentage into progress for the whole download."""
        percent = min(max(percent, 0.0), 100.0)
        self.status = "Downloading"
        if self._stream_count > 1:
            index = min(max(self._stream_index, 0), self._stream_count - 1)
            if index == 0:
                percent *= self.FIRST_STREAM_SHARE / 100
            else:
                self.status = "Downloading audio"
                share = (100 - self.FIRST_STREAM_SHARE) / (self._stream_count - 1)
                percent = self.FIRST_STREAM_SHARE + share * (index - 1 + percent / 100)
        # Size estimates wobble, so never let the bar run backwards
        self.percent = max(self.percent, percent)


def _video_identity(info: dict) -> Optional[str]:
    """Something that is the same whenever yt-dlp finds the same video, or None."""
    extractor = info.get("extractor_key") or info.get("ie_key") or "Generic"
    if extractor not in ("Generic", "HTML5MediaEmbed") and info.get("id"):
        return f"{extractor}:{info['id']}"
    # Elsewhere the id comes from the page's address, so go by the file itself
    formats = info.get("formats") or [info]
    url = formats[0].get("manifest_url") or formats[0].get("url")
    return stream_key(url) if url else None


class VimeoDownloader:
    """Main downloader class that orchestrates the download process."""
    
    def __init__(self, url: str, password: Optional[str] = None,
                 browser: str = "chrome", profile: Optional[str] = None,
                 skip_cookies: bool = False, referer_url: Optional[str] = None,
                 audio_url: Optional[str] = None):
        self.url = url
        self.password = password
        self.browser = browser
        self.profile = profile
        self.skip_cookies = skip_cookies
        self.referer_url = " ".join(referer_url.split()) if referer_url else None
        self.audio_url = audio_url  # Separate audio stream to mux with the video
        self.title: Optional[str] = None
        self.page_video: Optional[str] = None  # Identifies the video found on a page
        self.notes: List[str] = []  # Things the user should know about the result

        self.detector = None
        self.cookie_manager = CookieManager(browser, profile)
        self.cookie_access: Optional[CookieAccess] = None  # The login in use, if any
        self.command_builder = None
        self._process: Optional[subprocess.Popen] = None
        self._cancelled = False
        self._limiter: Optional[SpeedLimiter] = None

    def analyze(self) -> bool:
        """Analyse the video and prepare for download."""

        console.print(f"[cyan]Analysing video:[/cyan] {self.url}")

        self.detector = VimeoDetector(self.url)
        video_id, video_hash = self.detector.parse_url()

        if self.skip_cookies:
            console.print("[dim]Skipping cookie extraction[/dim]")
        else:
            self.cookie_access = self.cookie_manager.for_url(self.url)
            if self.cookie_access:
                console.print(f"[dim]Using cookies from: {self.cookie_access.label}[/dim]")
                self.detector.cookies = self.cookie_access.jar

        # If URL doesn't match known patterns, look for a video on the page
        if not video_id:
            console.print("[dim]URL not recognized, scanning webpage for embedded videos...[/dim]")

            # yt-dlp supports far more sites than we have patterns for, so ask it first
            if self._probe_webpage():
                # Keep the page URL: it is what lets yt-dlp fetch audio, video and headers together
                self.detector.source = VideoSource.WEBPAGE
                self.detector.is_master_playlist = True
                self.detector.video_id = video_id = "webpage"
            else:
                if self._cancelled:
                    return False
                video_id, video_hash = self._scrape_webpage()

        if not video_id:
            console.print("[red]✗ Could not find video URL - not a recognized video platform or webpage with embedded video[/red]")
            return False

        source = self.detector.source

        # Display detection results based on source
        if source == VideoSource.WEBPAGE:
            console.print(f"[green]✓ Video found on page:[/green] {self.title or self.url}")
        elif source == VideoSource.YOUTUBE:
            console.print(f"[green]✓ YouTube video detected[/green] (ID: {video_id})")
        elif source == VideoSource.SKILLSHARE:
            console.print(f"[green]✓ Skillshare/Cloudflare stream detected[/green] (ID: {video_id}...)")
        elif source == VideoSource.GETCOURSE:
            console.print(f"[green]✓ GetCourse stream detected[/green] (ID: {video_id}...)")
        elif source == VideoSource.KINESCOPE:
            console.print(f"[green]✓ Kinescope stream detected[/green] (ID: {video_id[:8]}...)")
        elif source == VideoSource.DIRECT_STREAM:
            console.print("[green]✓ Direct m3u8 stream URL detected[/green]")
        else:
            console.print(f"[green]✓ Video ID:[/green] {video_id}")
            if video_hash:
                console.print(f"[green]✓ Video hash:[/green] {video_hash}")

        # Detect type (skip for YouTube/Kinescope/GetCourse/Skillshare/direct streams - yt-dlp handles them)
        if source in (VideoSource.YOUTUBE, VideoSource.KINESCOPE, VideoSource.GETCOURSE, VideoSource.SKILLSHARE, VideoSource.DIRECT_STREAM, VideoSource.WEBPAGE):
            video_type = VimeoType.PUBLIC
        else:
            video_type = self.detector.detect_type()
            console.print(f"[green]✓ Video type:[/green] {video_type.value}")
        
        if source in (VideoSource.KINESCOPE, VideoSource.GETCOURSE, VideoSource.SKILLSHARE, VideoSource.DIRECT_STREAM):
            self._resolve_video_only_stream()

        self.command_builder = CommandBuilder(
            video_id, video_hash, video_type,
            self.password, self.cookie_access.browser_arg if self.cookie_access else None,
            original_url=self.url, source=source, referer_url=self.referer_url,
        )

        # Show warnings
        if video_type == VimeoType.PASSWORD_PROTECTED and not self.password:
            console.print("[yellow]⚠ Video is password-protected. Use --password flag.[/yellow]")
            return False
        
        if video_type == VimeoType.LOGIN_REQUIRED:
            console.print("[yellow]⚠ Video requires login.[/yellow]")
        
        if video_type == VimeoType.EMBED_ONLY:
            console.print("[yellow]⚠ Video is embed-only. You may need the embedding page URL.[/yellow]")
        
        return True

    def _cookies_file(self):
        """Context manager giving a temporary cookies file, or None if one isn't needed."""
        return self.cookie_access.ytdlp_file() if self.cookie_access else nullcontext()

    def _probe_webpage(self) -> bool:
        """
        Ask yt-dlp whether it can handle this page itself.

        Tries with the login first, then without: stale cookies can be worse
        than none. Leaves cookie_access set to whichever worked.
        """
        login = self.cookie_access
        for access in ([login, None] if login else [None]):
            if self._cancelled:
                return False
            self.cookie_access = access
            with self._cookies_file() as cookies_file:
                args = CommandBuilder(
                    None, None, VimeoType.PUBLIC, self.password, access.browser_arg if access else None,
                    original_url=self.url, source=VideoSource.WEBPAGE,
                    cookies_file=cookies_file, referer_url=self.referer_url,
                ).access_args()
                info = self._read_json(get_ytdlp_command() + args + [
                    "--dump-single-json", "--no-playlist", "--playlist-items", "1",
                    "--no-warnings", "-q", self.url,
                ])
            if not info:
                continue

            entries = info.get("entries")
            if entries is not None and not any(entries):
                continue
            self.title = info.get("title")
            self.page_video = _video_identity(next(filter(None, entries)) if entries else info)
            count = info.get("playlist_count") or 0
            if count > 1:
                self.notes.append(f"This page has {count} videos: only the first was downloaded")
            return True

        self.cookie_access = login
        return False

    def _read_json(self, cmd: list, timeout: int = 60) -> Optional[dict]:
        """Run a command that prints JSON. Can be stopped by cancel()."""
        try:
            self._process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                encoding="utf-8", errors="replace", env=child_env(),
                creationflags=no_window_flags(), **new_group_flags(),
            )
            if self._cancelled:  # Cancelled while it was starting
                kill_tree(self._process)
            output, _ = self._process.communicate(timeout=timeout)
            return json.loads(output) if self._process.returncode == 0 else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None
        finally:
            self._stop_process()

    def _stop_process(self) -> None:
        """Make sure the current child process has gone, whatever happened."""
        process, self._process = self._process, None
        if process and process.poll() is None:
            kill_tree(process)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()

    def _scrape_webpage(self) -> tuple:
        """Search the page source for a video URL. Returns (video_id, video_hash)."""
        cookies = self.cookie_access.jar if self.cookie_access else None
        found_urls = WebpageScraper(self.url, cookies).fetch_and_scan()
        if not found_urls:
            return None, None

        best_url, source = found_urls[0]
        console.print(f"[green]✓ Found embedded video:[/green] {source.value}")
        console.print(f"[dim]  {best_url[:80]}{'...' if len(best_url) > 80 else ''}[/dim]")
        if len(found_urls) > 1:
            console.print(f"[dim]  (and {len(found_urls) - 1} more video URL(s) found)[/dim]")

        # The page we found it on is the referer the video host expects
        self.referer_url = self.referer_url or self.url
        self.url = best_url
        self.detector = VimeoDetector(best_url, cookies)
        video_id, video_hash = self.detector.parse_url()
        self.page_video = f"{source.value}:{video_id}" if source in (
            VideoSource.VIMEO, VideoSource.YOUTUBE) else stream_key(best_url)
        return video_id, video_hash

    def _resolve_video_only_stream(self) -> None:
        """
        If the URL is a rendition without audio, switch to its master playlist.

        Leaves the URL alone when the user has supplied the audio themselves,
        when the stream has audio, or when we can't tell.
        """
        if self.audio_url:
            self.detector.is_master_playlist = True  # Audio is taken care of
            return

        playlist = fetch_playlist(self.url, self.referer_url)
        if playlist is None:
            return
        if is_master(playlist):
            self.detector.is_master_playlist = True
            return

        streams = probe_media(self.url, self.referer_url, timeout=20)
        if streams is None or not streams.has_video:
            return
        if streams.has_audio:
            self.detector.is_master_playlist = True
            return

        master = find_master(self.url, self.referer_url)
        if master:
            console.print("[green]✓ This link is video only: using its master playlist, which has the audio[/green]")
            self.url = master
            self.detector.url = master
            self.detector.is_master_playlist = True
        else:
            console.print("[bold yellow]⚠ WARNING: This link is video only and no master playlist was found.[/bold yellow]")
            console.print("[yellow]  Use the master playlist URL or add the audio stream with --audio-url.[/yellow]")
            self.detector.is_master_playlist = False

    def download(self, output_path: str = ".", use_aria2: bool = False,
                 dry_run: bool = False, fast: bool = False, filename: str = None,
                 show_progress: bool = True, quality: str = QUALITY_BEST,
                 max_height: Optional[int] = None, speed_limit: Optional[float] = None) -> bool:
        """Execute the download for the command line."""

        if not self.command_builder:
            console.print("[red]Run analyze() first[/red]")
            return False

        options = dict(output_path=output_path, use_aria2=use_aria2, fast=fast,
                       filename=filename, quality=quality, max_height=max_height, speed_limit=speed_limit)

        if dry_run:
            console.print("\n[cyan]Command that would be executed:[/cyan]")
            console.print(self.command_builder.get_command_string(False, **options), markup=False)
            if self.audio_url:
                console.print("[dim]followed by the audio stream, then an ffmpeg mux[/dim]")
            return True

        console.print("\n[cyan]Starting download...[/cyan]\n")

        if show_progress:
            result = self._download_with_progress(options)
        else:
            def echo(line: str) -> None:
                if not line.startswith(RESULT_PREFIX):
                    console.print(line, markup=False, highlight=False)
            result = self.execute(**options, machine_progress=False, on_line=echo)

        for warning in result.warnings:
            console.print(f"[bold yellow]⚠ {warning}[/bold yellow]")
        if result.ok:
            console.print("\n[green]✓ Download completed and checked[/green]")
            console.print(f"Saved to: {result.path}", style="dim", markup=False)
        else:
            console.print("\n[red]✗ Download failed[/red]")
            console.print(result.error, style="red", markup=False)
        return result.ok

    def _download_with_progress(self, options: dict) -> DownloadResult:
        """Execute download with rich progress bar."""
        with Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(bar_width=40),
            TaskProgressColumn(),
            TextColumn("{task.fields[speed]}"),
            TextColumn("{task.fields[eta]}"),
            console=console,
        ) as progress:
            task = progress.add_task("Starting...", total=100, speed="", eta="")

            def on_progress(percent: float, speed: str, eta: str, status: str) -> None:
                progress.update(task, completed=percent, description=status,
                                speed=speed, eta=f"ETA {eta}" if eta else "")

            def on_line(line: str) -> None:
                # Show important messages outside the progress bar
                if line.startswith(("ERROR:", "WARNING:", "[Merger]")):
                    console.print(line, style="dim", markup=False)

            return self.execute(**options, on_progress=on_progress, on_line=on_line)

    def cancel(self) -> None:
        """Stop the running download. Safe to call from another thread."""
        self._cancelled = True
        process = self._process
        if process:
            kill_tree(process)

    def set_speed_limit(self, megabits: Optional[float]) -> bool:
        """Change the limit of the running download. False if it has to wait for the next one."""
        limiter = self._limiter
        if not limiter or not megabits:
            return False
        limiter.set_limit(megabits)
        return True

    def reset_cancel(self) -> None:
        """Allow a cancelled download to be started again."""
        self._cancelled = False

    def execute(self, output_path: str = ".", filename: Optional[str] = None,
                on_progress: Optional[Callable[[float, str, str, str], None]] = None,
                on_line: Optional[Callable[[str], None]] = None,
                **options) -> DownloadResult:
        """
        Download, mux and then check the finished file.

        Used by both the CLI and the GUI. Other options go to
        CommandBuilder.build_ytdlp_command().
        """
        missing = missing_tools()
        if missing:
            return DownloadResult(False, error=(
                f"{' and '.join(missing)} not found. Audio and video can't be joined or checked "
                "without them, so please install ffmpeg and try again"))

        if filename:
            filename = self._free_name(output_path, filename)

        if is_network_path(output_path):
            # Working there would send everything across the network several times
            options["temp_path"] = str(local_temp_folder())

        limit = options.get("speed_limit")
        self._limiter = SpeedLimiter(limit) if limit and can_throttle() else None
        if self._limiter:
            options["proxy"] = self._limiter.url

        with self._limiter or nullcontext(), self._cookies_file() as cookies_file:
            self.command_builder.cookies_file = cookies_file
            try:
                if self.audio_url:
                    result = self._execute_separate_audio(output_path, filename, on_progress, on_line, options)
                else:
                    cmd = self.command_builder.build_ytdlp_command(output_path, filename=filename, **options)
                    result = self._run_ytdlp(cmd, ProgressParser(on_progress), on_line)
            finally:
                self.command_builder.cookies_file = None
                self._limiter = None

        if result.ok:
            if not self.audio_url:
                result.path = remux_to_mp4_if_safe(result.path)
            result.warnings = self.notes + result.warnings
        elif LOGIN_ERROR.search(result.error or "") and not self.skip_cookies and not self.cookie_access:
            reason = self.cookie_manager.problems[0] if self.cookie_manager.problems else "none were found for this site"
            result.error += f" (No login cookies were used: {reason})"
        return result

    def _free_name(self, folder: str, filename: str) -> str:
        """
        A filename that no finished video in the folder is using.

        yt-dlp takes a file with the right name as proof that it has already
        downloaded this video, even when it's a different one.
        """
        stem = safe_filename(filename) or self.command_builder.default_basename()
        try:
            taken = {Path(name).stem.lower() for name in os.listdir(folder)
                     if name.lower().endswith((".mp4", ".mkv", ".webm", ".mov", ".m4v"))}
        except OSError:
            return stem
        candidate, n = stem, 2
        while candidate.lower() in taken:
            candidate, n = f"{stem} ({n})", n + 1
        return candidate

    def _execute_separate_audio(self, output_path: str, filename: Optional[str],
                                on_progress, on_line, options: dict) -> DownloadResult:
        """Download the video and audio streams separately, then mux them."""
        builder = self.command_builder
        temp_path = options.pop("temp_path", None)
        work_dir = Path(temp_path or Path(output_path) / ".downloading") / uuid.uuid4().hex[:8]

        def scaled(start: float, end: float):
            if not on_progress:
                return None
            return lambda percent, speed, eta, status: on_progress(
                start + (end - start) * percent / 100, speed, eta, status)

        # Both are checked when they are muxed, so don't check them here
        video_cmd = builder.build_ytdlp_command(str(work_dir), filename="video", **options)
        video = self._run_ytdlp(video_cmd, ProgressParser(scaled(0, 90)), on_line, verify=False)
        if not video.ok:
            return video

        audio_cmd = builder.build_ytdlp_command(
            str(work_dir), filename="audio", url=self.audio_url, audio_only=True, **options)
        audio = self._run_ytdlp(audio_cmd, ProgressParser(scaled(90, 100)), on_line, verify=False)
        if not audio.ok:
            audio.error = f"Audio stream: {audio.error}" if audio.error else None
            return audio

        if on_progress:
            on_progress(100.0, "", "", "Merging audio and video...")
        stem = Path(output_path) / (safe_filename(filename) if filename else builder.default_basename())
        result = mux_streams(video.path, audio.path, work_dir / stem.name if temp_path else stem)
        if result.ok and temp_path:
            target = unique_path(stem.with_name(Path(result.path).name))
            target.parent.mkdir(parents=True, exist_ok=True)
            result.path = shutil.move(result.path, str(target))
        if result.ok:
            shutil.rmtree(work_dir, ignore_errors=True)
        else:
            result.error = f"{result.error}. The separate files are in {work_dir}"
        return result

    def _run_ytdlp(self, cmd: list, parser: ProgressParser,
                   on_line: Optional[Callable[[str], None]] = None,
                   verify: bool = True) -> DownloadResult:
        """Run one yt-dlp command to completion and check what it produced."""
        if self._cancelled:
            return DownloadResult(False, error="Cancelled", cancelled=True)

        try:
            self._process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding='utf-8',
                errors='replace',
                env=child_env(),
                creationflags=no_window_flags(),
                **new_group_flags(),
            )
            if self._cancelled:  # Cancelled while it was starting
                kill_tree(self._process)
            for line in self._process.stdout:
                parser.parse_line(line)
                if on_line and line.strip():
                    on_line(line.rstrip())
            returncode = self._process.wait()
        except OSError as e:
            return DownloadResult(False, error=f"Could not run yt-dlp: {e}")
        finally:
            self._stop_process()  # Still running if we were interrupted with Ctrl+C

        if self._cancelled:
            return DownloadResult(False, error="Cancelled", cancelled=True)
        if returncode != 0:
            return DownloadResult(False, error=parser.error or f"yt-dlp exited with code {returncode}")

        info = parser.file_info or {}
        if not verify:
            path = info.get("filepath")
            if path and os.path.isfile(path):
                return DownloadResult(True, path)
            return DownloadResult(False, error="yt-dlp finished but the output file is missing")
        return verify_download(
            info.get("filepath"),
            expected_duration=info.get("duration"),
            # "video+audio" means two streams were chosen, so both must be there
            expect_audio="+" in (info.get("format_id") or ""),
        )

    def list_formats(self) -> bool:
        """List available formats for the video."""

        if not self.command_builder:
            console.print("[red]Run analyze() first[/red]")
            return False

        console.print("\n[cyan]Available formats:[/cyan]\n")

        try:
            with self._cookies_file() as cookies_file:
                self.command_builder.cookies_file = cookies_file
                cmd = (get_ytdlp_command() + self.command_builder.access_args()
                       + ["-F", "--no-playlist", self.command_builder.get_url()])
                subprocess.run(cmd, check=True, env=child_env())
            return True
        except (subprocess.CalledProcessError, OSError):
            console.print("\n[red]✗ Failed to list formats[/red]")
            return False
