"""
Finding login cookies: the app's own login profile, then the user's browser.

Cookies are always kept with the site they belong to. They are read with
yt-dlp or by the browser itself, never decrypted here, because browsers change
how they encrypt them.
"""

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlparse

from .runtime import child_env, get_ytdlp_command, no_window_flags

# Reading cookies can mean starting a browser, so remember the answer for a
# while: enough for a batch of URLs, but short so that a new login is noticed.
# Failures are kept only briefly, because closing the browser may fix them.
CACHE_SECONDS = 60
FAILURE_CACHE_SECONDS = 20


# Short links redirect to the site that has the login
SHORT_LINKS = {"youtu.be": "www.youtube.com"}


@dataclass
class CookieAccess:
    """Cookies from one place, and how to hand them to yt-dlp."""
    label: str
    jar: MozillaCookieJar
    browser_arg: Optional[str] = None  # --cookies-from-browser value, if yt-dlp can read them itself

    def matches(self, url: str) -> bool:
        """True if any of these cookies would be sent to this site."""
        host = (urlparse(url).hostname or "").lower()
        host = SHORT_LINKS.get(host, host)
        return any(_domain_matches(host, cookie.domain) for cookie in self.jar)

    @contextmanager
    def ytdlp_file(self) -> Iterator[Optional[str]]:
        """A cookies file for yt-dlp that exists only inside the with block."""
        if self.browser_arg:
            yield None  # No need to write anything to disk
            return
        path = _new_temp_path()
        try:
            self.jar.save(path, ignore_discard=True, ignore_expires=True)
            yield path
        finally:
            _delete_temp(path)


def _domain_matches(host: str, cookie_domain: str) -> bool:
    """www.example.com gets cookies set for .example.com, but not the reverse."""
    domain = cookie_domain.lstrip(".").lower()
    return host == domain or host.endswith("." + domain)


# Cookie files hold logins in plain text, so they go in a folder only this user
# can open, and are cleared on exit in case the app is closed mid-download
_temp_folder: Optional[str] = None


def _new_temp_path() -> str:
    """Path for a new cookies file. The file itself isn't created."""
    global _temp_folder
    if _temp_folder is None or not os.path.isdir(_temp_folder):
        _temp_folder = tempfile.mkdtemp(prefix="vdl-cookies-")
        atexit.register(shutil.rmtree, _temp_folder, ignore_errors=True)
    return os.path.join(_temp_folder, f"{uuid.uuid4().hex}.txt")


def _delete_temp(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass  # Never written, or still in use: the folder is cleared on exit


def _load_jar(path: str) -> MozillaCookieJar:
    jar = MozillaCookieJar()
    jar.load(path, ignore_discard=True, ignore_expires=True)
    for cookie in jar:
        if cookie.expires == 0:  # yt-dlp's way of writing "until the browser closes"
            cookie.expires, cookie.discard = None, True
    return jar


def read_with_ytdlp(browser_arg: str) -> Tuple[Optional[MozillaCookieJar], str]:
    """Read a browser's cookies using yt-dlp. Returns (jar, problem)."""
    path = _new_temp_path()
    try:
        # yt-dlp needs a URL. This one isn't valid, so nothing is contacted.
        result = subprocess.run(
            [*get_ytdlp_command(), "--ignore-config", "--cookies-from-browser", browser_arg,
             "--cookies", path, "--simulate", "--no-warnings", "-q", "data:,"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            env=child_env(), creationflags=no_window_flags(),
        )
        if os.path.exists(path):
            return _load_jar(path), ""
        errors = [line[6:].strip() for line in result.stderr.splitlines() if line.startswith("ERROR:")]
        return None, errors[0] if errors else "yt-dlp could not read the cookies"
    except subprocess.TimeoutExpired:
        return None, "Reading the browser's cookies took too long"
    except (OSError, LoadError) as e:
        return None, f"Could not read the browser's cookies: {e}"
    finally:
        _delete_temp(path)


def read_with_browser() -> Tuple[Optional[MozillaCookieJar], str]:
    """Ask the browser itself for the login profile's cookies. Returns (jar, problem)."""
    from .browser_detect import export_profile_cookies
    try:
        jar = MozillaCookieJar()
        for cookie in export_profile_cookies():
            jar.set_cookie(cookie)
        return jar, ""
    except Exception as e:
        return None, f"Could not open the login profile: {str(e).splitlines()[0] if str(e) else e!r}"


_cache: Dict[tuple, Tuple[float, Optional[CookieAccess], str]] = {}
_cache_lock = threading.Lock()


def clear_cookie_cache() -> None:
    """Forget cookies already read, for example after logging in again."""
    _cache.clear()  # No lock: that could make the window wait for a browser


def _cached(key: tuple, read) -> Tuple[Optional[CookieAccess], str]:
    # Hold the lock while reading, so a batch of URLs reads the cookies once
    with _cache_lock:
        expires, access, problem = _cache.get(key, (0, None, ""))
        if time.monotonic() >= expires:
            access, problem = read()
            lifetime = CACHE_SECONDS if access else FAILURE_CACHE_SECONDS
            _cache[key] = (time.monotonic() + lifetime, access, problem)
        return access, problem


class CookieManager:
    """Choose the right cookies for a URL."""

    def __init__(self, browser: str = "chrome", profile: Optional[str] = None):
        self.browser = browser.lower()
        self.profile = profile
        self.problems: List[str] = []  # Why cookies couldn't be read, if they couldn't

    def for_url(self, url: str) -> Optional[CookieAccess]:
        """
        Cookies for the site in this URL, or None.

        The login profile comes first because it was set up for this app.
        """
        self.problems = []
        for source in (self._login_profile, self._browser):
            access, problem = source()
            if access and access.matches(url):
                return access
            if problem:
                self.problems.append(problem)
        if os.name == "nt" and self.browser in ("chrome", "edge"):
            # Its cookies are encrypted so that other programs can't read them
            self.problems.insert(0, f"{self.browser.title()} on Windows may not share its logins. "
                                    "Use Setup Profile in Settings, or --browser firefox on the command line")
        return None

    def _login_profile(self) -> Tuple[Optional[CookieAccess], str]:
        from .browser_detect import (
            get_detection_profile_dir, get_real_browser_name, is_detection_profile_setup,
        )
        if not is_detection_profile_setup():
            return None, ""

        browser_arg = f"{get_real_browser_name()}:{get_detection_profile_dir() / 'Default'}"

        def with_ytdlp():
            jar, problem = read_with_ytdlp(browser_arg)
            return (CookieAccess("login profile", jar, browser_arg) if jar else None), problem

        def with_browser():
            jar, problem = read_with_browser()
            return (CookieAccess("login profile", jar) if jar else None), problem

        def read():
            # Current Chrome on Windows only lets Chrome itself decrypt its cookies.
            # Elsewhere yt-dlp can do it without opening a browser.
            methods = (with_browser, with_ytdlp) if os.name == "nt" else (with_ytdlp, with_browser)
            problems = []
            for method in methods:
                access, problem = method()
                if access:
                    return access, ""
                if problem:
                    problems.append(problem)
            return None, problems[0] if problems else "The login profile has no cookies"

        return _cached(("login profile",), read)

    def _browser(self) -> Tuple[Optional[CookieAccess], str]:
        browser_arg = self.get_cookie_string_for_ytdlp()

        def read():
            jar, problem = read_with_ytdlp(browser_arg)
            return (CookieAccess(self.browser, jar, browser_arg) if jar else None), problem

        return _cached(("browser", browser_arg), read)

    def get_chrome_profile_number(self) -> Optional[str]:
        """
        Auto-detect Chrome profile number.
        Returns the profile name (e.g., 'Profile 1', 'Default').
        """
        if self.profile:
            return self.profile

        # Try to find Chrome user data directory
        if os.name == 'nt':  # Windows
            base_path = Path(os.environ.get('LOCALAPPDATA', '')) / 'Google' / 'Chrome' / 'User Data'
        elif os.name == 'posix':
            if 'darwin' in sys.platform:  # macOS
                base_path = Path.home() / 'Library' / 'Application Support' / 'Google' / 'Chrome'
            else:  # Linux
                base_path = Path.home() / '.config' / 'google-chrome'
        else:
            return None

        # Check for profiles
        if not base_path.exists():
            return None

        # Look for Default first, then Profile directories
        if (base_path / 'Default').exists():
            return 'Default'

        # Find numbered profiles
        for i in range(1, 20):
            profile_path = base_path / f'Profile {i}'
            if profile_path.exists():
                return f'Profile {i}'

        return None

    def get_cookie_string_for_ytdlp(self) -> str:
        """Get the cookie browser string for yt-dlp --cookies-from-browser flag."""
        profile = self.get_chrome_profile_number() if self.browser == "chrome" else self.profile
        return f"{self.browser}:{profile}" if profile else self.browser
