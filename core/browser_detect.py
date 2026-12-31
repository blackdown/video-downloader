"""
Browser-based video detection using Playwright.
Intercepts network requests to find video URLs on pages that require authentication.
"""

import os
import re
import sys
import shutil
import threading
import time
from collections import deque
from http.cookiejar import Cookie
from pathlib import Path
from typing import List, Dict, Optional, Callable

from typing import TYPE_CHECKING

from .auth import clear_cookie_cache
from .runtime import child_env, is_frozen, is_macos
from .lesson_menu import MenuEntry, load_whole_page, numbered_lessons, read_menu
from .stream_detect import DetectedVideo, Lesson, StreamCollector, parse_embed

if TYPE_CHECKING:
    from playwright.sync_api import Page, Request, Response


def _setup_bundled_browsers():
    """Set up Playwright browsers path for bundled exe."""
    if not is_frozen() or "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        return

    # When packaged, Playwright only looks inside the app unless told otherwise,
    # so fall back to where "playwright install" puts browsers
    if sys.platform == 'win32':
        installed = Path(os.environ.get('LOCALAPPDATA', '')) / 'ms-playwright'
    elif is_macos():
        installed = Path.home() / 'Library' / 'Caches' / 'ms-playwright'
    else:
        installed = Path.home() / '.cache' / 'ms-playwright'

    for browsers_dir in (Path(sys.executable).parent / "playwright-browsers", installed):
        if browsers_dir.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)
            print(f"[Playwright] Using browsers in: {browsers_dir}")
            return


def _get_real_browser_exe() -> Optional[str]:
    """
    Return the path to a real Chrome or Edge executable, preferring Chrome.
    Using a real browser binary avoids Cloudflare bot detection.
    """
    if os.name == 'nt':
        candidates = [
            # Chrome
            Path(os.environ.get('PROGRAMFILES', 'C:\\Program Files')) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe',
            Path(os.environ.get('PROGRAMFILES(X86)', 'C:\\Program Files (x86)')) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe',
            Path(os.environ.get('LOCALAPPDATA', '')) / 'Google' / 'Chrome' / 'Application' / 'chrome.exe',
            # Edge fallback
            Path(os.environ.get('PROGRAMFILES(X86)', 'C:\\Program Files (x86)')) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
            Path(os.environ.get('PROGRAMFILES', 'C:\\Program Files')) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
        ]
    elif is_macos():
        candidates = [
            folder / f'{name}.app' / 'Contents' / 'MacOS' / name
            for name in ('Google Chrome', 'Microsoft Edge')
            for folder in (Path('/Applications'), Path.home() / 'Applications')
        ]
    else:
        for cmd in ['google-chrome', 'google-chrome-stable', 'chromium-browser', 'chromium']:
            found = shutil.which(cmd)
            if found:
                print(f"[Detect] Found browser: {found}")
                return found
        return None

    for p in candidates:
        if p.exists():
            print(f"[Detect] Using browser: {p}")
            return str(p)
    return None


def get_real_browser_name() -> str:
    """yt-dlp's name for the browser that _get_real_browser_exe() finds."""
    exe = Path(_get_real_browser_exe() or '').name.lower()
    if 'edge' in exe:
        return 'edge'
    return 'chromium' if 'chromium' in exe else 'chrome'


# Set up browsers path before importing playwright
_setup_bundled_browsers()

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

try:
    from playwright_stealth import Stealth
    HAS_STEALTH = True
except ImportError:
    HAS_STEALTH = False


# Directory for app-specific browser profile
def get_detection_profile_dir() -> Path:
    """Get the directory for the detection browser profile."""
    # Store in user's app data
    if os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA', Path.home()))
    elif is_macos():
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = Path.home() / '.local' / 'share'
    return base / 'VideoDownloader' / 'detection-profile'


def is_detection_profile_setup() -> bool:
    """Check if the detection profile has been set up."""
    profile_dir = get_detection_profile_dir()
    # Check for a marker file that indicates setup is complete
    return (profile_dir / '.profile-ready').exists()


# Closing the last window doesn't quit an app on macOS, and setup only
# finishes once the browser has quit
BROWSER_CLOSE_HINT = "Quit the browser (Cmd+Q)" if is_macos() else "Close the browser"


# Playwright starts Chrome with a stand-in for the system keychain. A profile
# set up in ordinary Chrome can't be decrypted that way, which loses its logins.
IGNORED_DEFAULT_ARGS = ['--enable-automation', '--use-mock-keychain', '--password-store=basic']


def export_profile_cookies() -> List[Cookie]:
    """
    Read the login profile's cookies by opening it in its own browser.

    Raises an exception if the profile can't be opened, for example because
    its browser is still running.
    """
    if not HAS_PLAYWRIGHT:
        raise ImportError("Playwright is not installed")

    with sync_playwright() as p:
        launch_kwargs = dict(
            user_data_dir=str(get_detection_profile_dir()),
            headless=True,
            args=['--no-first-run', '--no-default-browser-check'],
            ignore_default_args=IGNORED_DEFAULT_ARGS,
        )
        exe = _get_real_browser_exe()
        if exe:
            launch_kwargs['executable_path'] = exe
        context = p.chromium.launch_persistent_context(**launch_kwargs)
        try:
            cookies = context.cookies()
        finally:
            context.close()

    return [
        Cookie(
            version=0, name=c['name'], value=c['value'], port=None, port_specified=False,
            domain=c['domain'], domain_specified=c['domain'].startswith('.'),
            domain_initial_dot=c['domain'].startswith('.'),
            path=c['path'], path_specified=True, secure=c['secure'],
            expires=int(c['expires']) if c['expires'] > 0 else None,  # -1: until the browser closes
            discard=c['expires'] <= 0, comment=None, comment_url=None, rest={},
        )
        for c in cookies
    ]


def reset_detection_profile() -> None:
    """Reset the detection profile (remove the ready marker)."""
    profile_dir = get_detection_profile_dir()
    ready_file = profile_dir / '.profile-ready'
    if ready_file.exists():
        ready_file.unlink()
        print(f"[Setup] Profile reset - will need to log in again")


def setup_detection_profile(on_complete: Optional[Callable[[bool, str], None]] = None) -> None:
    """
    Set up the detection profile by launching a browser for the user to log in.

    Args:
        on_complete: Callback(success, message) when setup is complete
    """
    def run_setup():
        import subprocess
        import time

        profile_dir = get_detection_profile_dir()
        profile_dir.mkdir(parents=True, exist_ok=True)

        exe = _get_real_browser_exe()
        if not exe:
            if on_complete:
                on_complete(False, "No Chrome or Edge installation found.")
            return

        print(f"[Setup] Launching browser (no automation): {exe}")
        print("")
        print("=" * 50)
        print("SETUP: Log in to your video sites in the browser window.")
        print(f"{BROWSER_CLOSE_HINT} when you're done.")
        print("=" * 50)

        try:
            # Launch Chrome/Edge as a plain process — no CDP, invisible to Cloudflare
            proc = subprocess.Popen([
                exe,
                f'--user-data-dir={profile_dir}',
                '--no-first-run',
                '--no-default-browser-check',
                'about:blank',
            ], env=child_env())
            print(f"[Setup] Browser open (PID {proc.pid}). Waiting for close...")
            proc.wait()
            print("[Setup] Browser closed, saving profile...")

            (profile_dir / '.profile-ready').touch()
            clear_cookie_cache()
            print("[Setup] Profile saved successfully!")

            if on_complete:
                on_complete(True, "Profile setup complete! You can now detect videos.")

        except Exception as e:
            print(f"[Setup] Error: {e}")
            if on_complete:
                on_complete(False, f"Setup failed: {e}")

    # Run in thread to not block UI
    thread = threading.Thread(target=run_setup, daemon=True)
    thread.start()
    return thread


# Enough for any course, but stops a page that keeps growing
MAX_MENU_ENTRIES = 500


class DetectionStopped(Exception):
    """The person pressed Stop or closed the window."""


class BrowserDetector:
    """
    Detects videos by watching the network requests of a real browser.
    Uses Playwright with the login profile to access authenticated pages.
    """

    def __init__(self, browser: str = "chrome", headless: bool = False):
        """
        Initialize the browser detector.

        Args:
            browser: Browser to use ("chrome", "firefox", "edge")
            headless: Run in headless mode (may not work with all sites)
        """
        self.browser = browser.lower()
        self.headless = headless
        self._stop = threading.Event()
        self._discard = False  # Stopped because nobody wants the results
        self._responses: deque = deque()   # Waiting to be looked at
        self._titles: Dict[str, tuple] = {}  # Request URL -> (page title, lesson)
        self._title: tuple = (None, None)
        self._last_request = 0.0
        self._collector = StreamCollector()

    def stop(self, discard: bool = False) -> None:
        """
        Stop detecting and close the browser. Safe to call from another thread.

        What has been found is still reported, unless it is to be discarded.
        """
        self._discard = discard
        self._stop.set()

    def get_browser_profile_path(self) -> Optional[str]:
        """Get the path to the browser's user data directory."""
        if os.name == 'nt':  # Windows
            localappdata = os.environ.get('LOCALAPPDATA', '')
            appdata = os.environ.get('APPDATA', '')

            if self.browser == "chrome":
                path = Path(localappdata) / 'Google' / 'Chrome' / 'User Data'
            elif self.browser == "firefox":
                # Firefox uses profiles differently - find the default profile
                # First check standard installation
                profiles_path = Path(appdata) / 'Mozilla' / 'Firefox' / 'Profiles'

                # If not found, check Microsoft Store installation
                if not profiles_path.exists():
                    packages_path = Path(localappdata) / 'Packages'
                    if packages_path.exists():
                        for pkg in packages_path.iterdir():
                            if 'firefox' in pkg.name.lower() or 'mozilla' in pkg.name.lower():
                                store_profiles = pkg / 'LocalCache' / 'Roaming' / 'Mozilla' / 'Firefox' / 'Profiles'
                                if store_profiles.exists():
                                    profiles_path = store_profiles
                                    break

                if profiles_path.exists():
                    # Find default profile (prefer .default-release, then .default)
                    for suffix in ['.default-release', '.default']:
                        for profile in profiles_path.iterdir():
                            if profile.is_dir() and profile.name.endswith(suffix):
                                return str(profile)
                    # Fallback: any profile with 'default' in name
                    for profile in profiles_path.iterdir():
                        if profile.is_dir() and 'default' in profile.name.lower():
                            return str(profile)
                return None
            elif self.browser == "edge":
                path = Path(localappdata) / 'Microsoft' / 'Edge' / 'User Data'
            else:
                return None

            return str(path) if path.exists() else None
        else:
            # macOS/Linux paths
            home = Path.home()
            if self.browser == "chrome":
                if is_macos():
                    path = home / 'Library' / 'Application Support' / 'Google' / 'Chrome'
                else:
                    path = home / '.config' / 'google-chrome'
            elif self.browser == "firefox":
                if is_macos():
                    path = home / 'Library' / 'Application Support' / 'Firefox' / 'Profiles'
                else:
                    path = home / '.mozilla' / 'firefox'
                # Find default profile
                if path.exists():
                    for profile in path.iterdir():
                        if profile.is_dir() and 'default' in profile.name.lower():
                            return str(profile)
                return None
            else:
                return None

            return str(path) if path.exists() else None

    def _handle_request(self, request: "Request") -> None:
        """Note what was playing when a request was made, as its response may come much later."""
        self._last_request = time.monotonic()
        self._titles.setdefault(request.url, self._title)

    def _handle_response(self, response: "Response") -> None:
        # Reading a response has to wait until the browser is idle
        self._responses.append(response)

    def _process_responses(self) -> None:
        """Pass everything fetched so far to the collector."""
        while self._responses:
            response = self._responses.popleft()
            try:
                if response.status not in (200, 206, 304):
                    continue
                request = response.request
                frame_url, page_url = "", None
                try:
                    frame = request.frame
                    frame_url = frame.url
                    page_url = frame.page.url if frame == frame.page.main_frame else None
                except Exception:
                    pass  # Requests made by a service worker have no frame

                title, lesson = self._titles.get(request.url, (None, None))
                title = title or self._title[0]
                # Inside an embedded player, the player's own address is what counts
                referer = page_url or request.headers.get("referer") or frame_url or None

                if request.resource_type == "document":
                    top_level = page_url is not None
                    parent = None if top_level else frame.parent_frame.url
                    self._collector.add_document(response.url, title, lesson, referer=parent)
                else:
                    self._collector.add_response(
                        response.url, response.headers.get("content-type", ""), request.resource_type,
                        response.text, title, lesson, referer, frame_url)
            except Exception as e:
                if "has been closed" in str(e):
                    raise
                print(f"[Detect] Could not check a request: {str(e).splitlines()[0] if str(e) else e!r}")

    def _wait(self, page: "Page", milliseconds: int, until: Optional[Callable[[], bool]] = None) -> bool:
        """Let the page run while looking at what it fetches. True if until() came true."""
        end = time.monotonic() + milliseconds / 1000
        while True:
            if self._stop.is_set():
                raise DetectionStopped()
            page.wait_for_timeout(150)
            self._process_responses()
            if until and until():
                return True
            if time.monotonic() >= end:
                return False

    def _quiet(self, seconds: float) -> bool:
        return time.monotonic() - self._last_request > seconds

    def _update_title(self, page: "Page") -> None:
        try:
            self._title = (page.title() or None, None)
        except Exception:
            pass  # The page is changing

    def detect_videos(
        self,
        url: str,
        timeout: int = 15000,
        progress_callback: Optional[Callable[[str], None]] = None,
        video_found_callback: Optional[Callable[["DetectedVideo"], None]] = None,
        use_dedicated_profile: bool = True,
        whole_course: bool = True,
    ) -> List[DetectedVideo]:
        """
        Detect video URLs on a page by intercepting network requests.

        Args:
            url: The page URL to scan
            timeout: How long to wait for video requests (milliseconds)
            progress_callback: Optional callback for progress updates
            video_found_callback: Optional callback when a video is found (for real-time UI)
            use_dedicated_profile: Use the app's dedicated profile (doesn't require closing browser)
            whole_course: Visit every lesson in the page's menu, if it has one

        Returns:
            List of detected video URLs
        """
        if not HAS_PLAYWRIGHT:
            raise ImportError(
                "Playwright is not installed. "
                "Install it with: pip install playwright && playwright install chromium"
            )

        progress = progress_callback or (lambda message: None)
        self._collector = StreamCollector(on_change=video_found_callback)

        # Determine which profile to use
        if use_dedicated_profile:
            profile_path = str(get_detection_profile_dir())
            print(f"[Detect] Using dedicated profile at: {profile_path}")
            if not is_detection_profile_setup():
                raise RuntimeError(
                    "Detection profile not set up yet.\n"
                    "Click 'Setup Profile' to log in first."
                )
            progress("Launching detection browser...")
        else:
            profile_path = self.get_browser_profile_path()
            if not profile_path:
                raise RuntimeError(
                    f"Could not find {self.browser.title()} profile directory.\n"
                    f"Make sure {self.browser.title()} is installed and has been run at least once.\n"
                    f"Or try a different browser (Chrome/Edge) in settings."
                )
            progress(f"Launching {self.browser}...")

        with sync_playwright() as p:
            if HAS_STEALTH:
                Stealth().hook_playwright_context(p)
                print("[Detect] Stealth mode active")

            # Launch browser with profile
            try:
                if use_dedicated_profile:
                    # Prefer a real browser binary to avoid Cloudflare bot detection
                    exe = _get_real_browser_exe()
                    if exe:
                        print(f"[Detect] Launching with real browser: {exe}")
                    else:
                        print("[Detect] Launching Playwright Chromium (no real browser found)...")
                    launch_kwargs = dict(
                        user_data_dir=profile_path,
                        headless=self.headless,
                        args=[
                            '--disable-blink-features=AutomationControlled',
                            '--no-first-run',
                            '--no-default-browser-check',
                        ],
                        ignore_default_args=IGNORED_DEFAULT_ARGS,
                        viewport={'width': 1280, 'height': 800},
                    )
                    if exe:
                        launch_kwargs['executable_path'] = exe
                    browser = p.chromium.launch_persistent_context(**launch_kwargs)
                    print(f"[Detect] Browser launched, pages: {len(browser.pages)}")
                elif self.browser == "firefox":
                    # Firefox uses a different approach
                    browser = p.firefox.launch_persistent_context(
                        user_data_dir=profile_path,
                        headless=self.headless,
                        viewport={'width': 1280, 'height': 800},
                    )
                else:
                    # Chrome/Edge with stealth settings — use executable_path for reliability
                    exe = _get_real_browser_exe()
                    browser = p.chromium.launch_persistent_context(
                        user_data_dir=profile_path,
                        executable_path=exe,
                        headless=self.headless,
                        args=[
                            '--disable-blink-features=AutomationControlled',
                        ],
                        ignore_default_args=IGNORED_DEFAULT_ARGS,
                        viewport={'width': 1280, 'height': 800},
                    )
            except Exception as e:
                error_msg = str(e)
                # Log the full error for debugging
                print(f"[DEBUG] Browser launch error: {error_msg[:500]}")

                if "Target page, context or browser has been closed" in error_msg:
                    raise RuntimeError(
                        f"Cannot access {self.browser} profile - the browser appears to be running.\n"
                        f"Please close {self.browser.title()} completely (including system tray) and try again."
                    )
                elif "user data directory is already in use" in error_msg.lower():
                    raise RuntimeError(
                        f"{self.browser.title()} is currently running.\n"
                        f"Please close it completely and try again."
                    )
                elif "process did exit" in error_msg.lower():
                    # Browser crashed during launch
                    raise RuntimeError(
                        f"{self.browser.title()} crashed during launch.\n"
                        f"Make sure {self.browser.title()} is completely closed and try again."
                    )
                else:
                    raise

            try:
                # Watch every tab and frame, in case the video opens in a new one
                browser.on("request", self._handle_request)
                browser.on("response", self._handle_response)
                page = browser.new_page()
                self._scan(page, url, timeout, progress, whole_course)
            except DetectionStopped:
                print("[Detect] Stopped")
            except Exception as e:
                if "has been closed" not in str(e):
                    raise
                print("[Detect] The browser was closed, so using what was found so far")
            finally:
                try:
                    browser.close()
                except Exception:
                    pass  # Already closed
                clear_cookie_cache()  # They may have logged in to something

        if self._discard:
            return []
        progress("Checking what was found...")
        videos = self._collector.finish()
        progress(f"Detection complete. Found {len(videos)} video(s).")
        return videos

    def _scan(self, page: "Page", url: str, timeout: int, progress: Callable[[str], None],
              whole_course: bool) -> None:
        """Open the page, start its video and step through any list of lessons."""
        videos = self._collector.videos

        if re.search(r"://([^/]*\.)?skillshare\.com/", url):
            # Language prefixes and project tabs can redirect away from the lessons
            url = url.replace('/en/', '/').replace('/projects', '')

        progress("Loading page...")
        print(f"[Detect] Loading: {url}")
        page.goto(url, wait_until="domcontentloaded", timeout=30000)

        # A Cloudflare check replaces the page for a while
        for i in range(60):
            self._update_title(page)
            title = (self._title[0] or "").lower()
            if "just a moment" not in title and "checking" not in title:
                break
            if i % 5 == 0:
                progress(f"Waiting for security check... ({i}s)")
            self._wait(page, 1000)

        progress("Waiting for video requests...")
        self._wait(page, timeout, until=lambda: self._quiet(2))
        self._update_title(page)

        # On YouTube and Vimeo a list of videos is suggestions, not lessons
        whole_course = whole_course and not parse_embed(page.url)
        if whole_course and self._collector.count == 0:
            listing = self._read_listing(page, progress)
            if listing:
                self._scan_listing(page, listing, progress)
                return

        if not videos:
            progress("Trying to start the video...")
            self._start_playback(page)

        if whole_course:
            page_title = self._title[0]
            if not self._scan_lessons(page, progress):
                self._scan_numbers(page, url, page_title, progress)

    def _start_playback(self, page: "Page") -> bool:
        """Press play, in the page or in an embedded player. True if a video started."""
        play_selectors = [
            'button[aria-label*="play" i]',
            'button[class*="play" i]',
            '.vjs-big-play-button',
            '.play-button',
            '[data-testid="play-button"]',
        ]
        before = self._collector.activity

        def found():
            return self._collector.activity > before

        for frame in page.frames:
            for selector in play_selectors:
                try:
                    button = frame.locator(selector).first
                    if not button.is_visible():
                        continue
                    button.click(timeout=3000)
                except Exception:
                    continue
                if self._wait(page, 3000, until=found):
                    return True

        # No button worked, so tell the video elements themselves to play
        for frame in page.frames:
            try:
                frame.evaluate("""() => document.querySelectorAll('video').forEach(v => {
                    v.muted = true; v.play().catch(() => {});
                })""")
            except Exception:
                continue
        return self._wait(page, 3000, until=found)

    def _read_listing(self, page: "Page", progress: Callable[[str], None]) -> List[MenuEntry]:
        """The videos on a page that only links to them, or an empty list for any other page."""
        def is_listing(entries: List[MenuEntry]) -> bool:
            linked = sum(1 for e in entries if e.href)
            return linked > 1 and linked > 0.7 * len(entries) and not any(e.heading for e in entries)

        found: Dict[str, MenuEntry] = {}
        idle = 0
        while idle < 2 and len(found) < MAX_MENU_ENTRIES:
            entries = self._read_menu(page, allow_listing=True)
            if not found and not is_listing(entries):
                return []
            # Keep what was seen earlier: long lists can drop what has scrolled away
            new = {e.href: e for e in entries if e.href and e.href not in found}
            found.update(new)
            progress(f"Found a list of {len(found)} videos...")
            try:
                moved = load_whole_page(page)
            except Exception as e:
                if "has been closed" in str(e):
                    raise
                break
            idle = 0 if new and moved else idle + 1
            self._wait(page, 1500)
        return list(found.values())[:MAX_MENU_ENTRIES]

    def _scan_listing(self, page: "Page", listing: List[MenuEntry], progress: Callable[[str], None]) -> None:
        """
        Visit the page of each video in a list.

        The list is settled first. Those pages often have lists of their own, which
        would lead away from the one that was asked for.
        """
        print(f"[Detect] This page is a list of {len(listing)} videos")
        found = 0
        for position, entry in enumerate(listing, 1):
            progress(f"{position} of {len(listing)}: {entry.title[:50]} ({len(self._collector.videos)} found)")
            if self._visit(page, entry, [], Lesson(position, entry.title)) == "lesson":
                found += 1
            else:
                print(f"[Detect] No video found for: {entry.title}")
        print(f"[Detect] Visited {len(listing)} pages, {found} with a video")

    def _scan_lessons(self, page: "Page", progress: Callable[[str], None]) -> int:
        """
        Visit every lesson in the page's menu so that each one loads its video.

        The menu is read again each time, because opening a lesson often redraws
        it and opening a group adds more. Returns how many had a video.
        """
        start_url = page.url
        first_videos = list(self._collector.videos)
        done, silent = set(), []
        lessons = 0

        while len(done) < MAX_MENU_ENTRIES:
            menu = self._read_menu(page)
            if not menu and lessons and page.url != start_url:
                page.goto(start_url, wait_until="domcontentloaded", timeout=30000)
                self._settle(page)
                menu = self._read_menu(page)
            entry = next((e for e in menu if e.key not in done and (e.href or e.visible)), None)
            if entry is None:
                break
            done.add(entry.key)

            known = sum(1 for e in menu if not e.heading)
            progress(f"{entry.title[:50]} ({len(self._collector.videos)} found, {known} in the menu)")
            position = lessons + len(silent) + 1
            result = self._visit(page, entry, menu, Lesson(position, entry.title))
            if result == "lesson":
                lessons += 1
            elif result == "nothing":
                silent.append((entry, position))

        print(f"[Detect] Visited {lessons + len(silent)} menu entries, {lessons} with a video")

        # The lesson that was already open doesn't load its video again when it's
        # chosen, so work out which one it was
        unnamed = [v for v in first_videos if not v.lesson]
        candidates = [s for s in silent if s[0].current] or silent
        if len(unnamed) == 1 and len(candidates) == 1:
            entry, position = candidates[0]
            self._collector.set_lesson(unnamed[0], Lesson(position, entry.title))
        return lessons

    def _scan_numbers(self, page: "Page", url: str, page_title: Optional[str],
                      progress: Callable[[str], None]) -> None:
        """Without a menu, count through addresses such as ?lesson_id=1.3 until they run out."""
        address = numbered_lessons(url)
        if not address:
            return

        opened = list(self._collector.videos)

        def name(number: str) -> str:
            return f"{number} {page.title() or page_title or 'Lesson'}"

        def visit(*numbers) -> bool:
            target, number = address(*numbers)
            position = numbers[0] * 1000 + numbers[1] if len(numbers) > 1 else numbers[0]
            if number == address.current:
                for video in opened:
                    if not video.lesson:
                        self._collector.set_lesson(video, Lesson(position, f"{number} {page_title or 'Lesson'}"))
                return True  # Already open
            progress(f"Lesson {number} ({len(self._collector.videos)} found)")
            before, count = self._collector.activity, self._collector.count
            self._process_responses()
            self._titles.clear()
            lesson = Lesson(position, f"{number} {page_title or 'Lesson'}")
            self._title = (page_title, lesson)
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                if "has been closed" in str(e):
                    raise
                return False
            if not self._settle(page, before):
                self._start_playback(page)
            for video in self._collector.videos:
                if video.lesson == lesson and name(number) != lesson.title:
                    self._collector.set_lesson(video, Lesson(position, name(number)))
            # Many sites show the first lesson again for a number they don't have
            return self._collector.count > count

        def count_up(visit_one: Callable[[int], bool]) -> bool:
            """Visit 1, 2, 3 and so on, allowing for one lesson without a video."""
            found, misses, n = False, 0, 1
            while misses < 2 and n < MAX_MENU_ENTRIES:
                if visit_one(n):
                    found, misses = True, 0
                else:
                    misses += 1
                n += 1
            return found

        if address.chapters:
            from_zero = address.current.startswith("0")
            chapter = 0 if from_zero else 1
            while count_up(lambda lesson: visit(chapter, lesson)):
                chapter += 1
            if not from_zero:
                # Some courses have an introduction numbered 0. It's tried last because a
                # site without one may show lesson 1, which would then get the wrong name.
                count_up(lambda lesson: visit(0, lesson))
        else:
            count_up(visit)

    def _read_menu(self, page: "Page", allow_listing: bool = False) -> List[MenuEntry]:
        try:
            return read_menu(page, allow_listing)
        except Exception as e:
            if "has been closed" in str(e):
                raise
            # The page was changing: give it a moment
            self._wait(page, 1000)
            try:
                return read_menu(page, allow_listing)
            except Exception as again:
                print(f"[Detect] Could not read the menu: {str(again).splitlines()[0]}")
                return []

    def _settle(self, page: "Page", before: Optional[int] = None) -> bool:
        """Wait for the page to finish loading, or for a video. True if there was one."""
        start = time.monotonic()
        before = self._collector.activity if before is None else before
        self._wait(page, 10000, until=lambda: self._collector.activity > before
                   or (time.monotonic() - start > 1.5 and self._quiet(1.5)))
        return self._collector.activity > before

    def _visit(self, page: "Page", entry: MenuEntry, menu: List[MenuEntry], lesson: Lesson) -> str:
        """Open a menu entry. Returns "lesson", "heading" or "nothing"."""
        def shown():
            return {e.key for e in self._read_menu(page) if e.visible or e.href}

        self._process_responses()
        before, url, others = self._collector.activity, page.url, set(page.context.pages)
        # Forget earlier requests, so a repeat is credited to this lesson
        self._titles.clear()
        self._title = (self._title[0], lesson)
        try:
            if entry.href:
                page.goto(entry.href, wait_until="domcontentloaded", timeout=30000)
            else:
                self._click(page, entry)
        except Exception as e:
            if "has been closed" in str(e):
                raise
            print(f"[Detect] Skipped {entry.title}: {str(e).splitlines()[0]}")
            return "nothing"

        found = self._settle(page, before)
        if not found and not entry.href and page.url == url:
            old = {e.key for e in menu if e.visible or e.href}
            new = shown()
            if new != old or entry.heading:
                if not new - old and old - new:
                    # It was open and that closed it, so open it again
                    again = next((e for e in self._read_menu(page) if e.key == entry.key), None)
                    if again:
                        self._click(page, again)
                        self._wait(page, 600)
                return "heading"
        if not found:
            found = self._start_playback(page)

        for extra in set(page.context.pages) - others:
            extra.close()  # Opened in a new tab, which has been watched too
        return "lesson" if found else "nothing"

    @staticmethod
    def _click(page: "Page", entry: MenuEntry) -> None:
        target = page.locator(f'[data-vdl="{entry.index}"]')
        try:
            target.click(timeout=2500)
        except Exception as e:
            if "has been closed" in str(e):
                raise
            target.evaluate("e => e.click()", timeout=2500)  # Something is covering it


def detect_videos_async(
    url: str,
    browser: str = "chrome",
    headless: bool = False,
    timeout: int = 15000,
    use_dedicated_profile: bool = True,
    whole_course: bool = True,
    on_complete: Optional[Callable[[List[DetectedVideo], Optional[str]], None]] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    on_video_found: Optional[Callable[[DetectedVideo], None]] = None,
) -> BrowserDetector:
    """
    Run video detection in a background thread. Callbacks run in that thread.

    Args:
        url: Page URL to scan
        browser: Browser to use (ignored if use_dedicated_profile=True)
        headless: Run headless
        timeout: Detection timeout
        use_dedicated_profile: Use app's dedicated profile (default True, doesn't require closing browser)
        whole_course: Visit every lesson in the page's menu, if it has one
        on_complete: Callback when complete (videos, error_message)
        on_progress: Callback for progress updates
        on_video_found: Callback for each video, called again if its title changes

    Returns:
        The detector, whose stop() ends detection early
    """
    detector = BrowserDetector(browser=browser, headless=headless)

    def run():
        try:
            videos = detector.detect_videos(
                url,
                timeout=timeout,
                progress_callback=on_progress,
                video_found_callback=on_video_found,
                use_dedicated_profile=use_dedicated_profile,
                whole_course=whole_course,
            )
            if on_complete:
                on_complete(videos, None)
        except Exception as e:
            if on_complete:
                on_complete([], str(e))

    threading.Thread(target=run, daemon=True).start()
    return detector


# Check if Playwright is available
def is_playwright_available() -> bool:
    """Check if Playwright is installed and ready."""
    return HAS_PLAYWRIGHT
