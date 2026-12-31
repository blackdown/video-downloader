"""Logins: found, used for the right site only, and not left lying around."""

import os
import sqlite3
import sys
import time

import pytest

import core.auth as auth
import core.browser_detect as browser_detect
from core.downloader import VimeoDownloader


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No real login profile, nothing remembered from the last test."""
    monkeypatch.setattr(browser_detect, "get_detection_profile_dir", lambda: tmp_path / "login-profile")
    auth.clear_cookie_cache()


@pytest.fixture
def firefox(tmp_path):
    """A Firefox profile that is logged in to the test server and another site."""
    profile = tmp_path / "firefox"
    profile.mkdir()
    db = sqlite3.connect(profile / "cookies.sqlite")
    db.execute("CREATE TABLE moz_cookies (host, name, value, path, expiry, isSecure)")
    expiry = int(time.time()) + 86400
    db.executemany("INSERT INTO moz_cookies VALUES (?,?,?,'/',?,0)", [
        ("127.0.0.1", "session", "secret", expiry),
        (".youtube.com", "yt", "private", expiry),
    ])
    db.commit()
    db.close()
    return str(profile)


def downloader(url, firefox, **kwargs):
    return VimeoDownloader(url, browser="firefox", profile=firefox, **kwargs)


def use_login_profile_file(monkeypatch, firefox):
    """Have the login profile supply a cookie jar, as it does on Windows."""
    jar, _ = auth.read_with_ytdlp(f"firefox:{firefox}")
    monkeypatch.setattr(auth.CookieManager, "_login_profile",
                        lambda self: (auth.CookieAccess("login profile", jar), ""))


@pytest.mark.parametrize("from_file", [False, True])
def test_members_page(server, tmp_path, firefox, monkeypatch, from_file):
    if from_file:
        use_login_profile_file(monkeypatch, firefox)
    page = f"{server}/members/page.html"
    assert not VimeoDownloader(page, skip_cookies=True).analyze()

    d = downloader(page, firefox)
    assert d.analyze()
    result = d.execute(str(tmp_path / "out"), filename="clip")
    assert result.ok and result.has_audio, result.error
    assert os.listdir(auth._temp_folder) == []


@pytest.mark.parametrize("from_file", [False, True])
def test_login_is_not_sent_to_other_sites(server, site, tmp_path, firefox, monkeypatch, requests_seen, from_file):
    if from_file:
        use_login_profile_file(monkeypatch, firefox)
    elsewhere = server.replace("127.0.0.1", "localhost")
    (site / "embed.html").write_text(
        f'<html><head><title>Embed</title></head><video><source src="{elsewhere}/master.m3u8" '
        'type="application/x-mpegURL"></video></html>')
    d = downloader(f"{server}/embed.html", firefox)
    assert d.analyze()
    assert d.execute(str(tmp_path / "out"), filename="clip").ok

    assert any(cookie for host, _, cookie in requests_seen if host == "127.0.0.1")
    other = [cookie for host, _, cookie in requests_seen if host == "localhost"]
    assert other and not any(other)
    assert not any("private" in cookie for _, _, cookie in requests_seen)


@pytest.mark.parametrize("url, expected", [
    ("https://www.youtube.com/watch?v=x", True),
    ("https://youtu.be/x", True),
    ("https://notyoutube.com/", False),
    ("https://vimeo.com/1", False),
])
def test_site_matching(firefox, url, expected):
    manager = auth.CookieManager("firefox", firefox)
    assert bool(manager.for_url(url)) == expected


def test_unreadable_browser_is_explained(server, tmp_path):
    d = VimeoDownloader(f"{server}/members/master.m3u8", browser="firefox", profile=str(tmp_path / "none"))
    assert d.analyze()
    result = d.execute(str(tmp_path / "out"), filename="clip")
    assert not result.ok
    assert "403" in result.error and "No login cookies were used" in result.error
    assert "could not find firefox cookies" in result.error


def test_batch_reads_browser_once(firefox, monkeypatch):
    reads = []
    real = auth.read_with_ytdlp
    monkeypatch.setattr(auth, "read_with_ytdlp", lambda arg: reads.append(arg) or real(arg))
    for _ in range(5):
        assert auth.CookieManager("firefox", firefox).for_url("https://youtube.com/")
    assert len(reads) == 1


def test_cookies_folder_is_private(firefox):
    auth.read_with_ytdlp(f"firefox:{firefox}")
    if os.name != "nt":
        assert os.stat(auth._temp_folder).st_mode & 0o077 == 0
    assert os.listdir(auth._temp_folder) == []


def test_login_profile_is_read_by_its_browser(tmp_path):
    """Set a login in a real browser profile, then read it back both ways."""
    playwright = pytest.importorskip("playwright.sync_api")
    exe = browser_detect._get_real_browser_exe()
    if not exe:
        pytest.skip("Chrome, Edge or Chromium is needed")
    with playwright.sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(tmp_path / "login-profile"), executable_path=exe, headless=True,
            ignore_default_args=browser_detect.IGNORED_DEFAULT_ARGS)
        context.add_cookies([{"name": "session", "value": "secret", "domain": ".example.com", "path": "/",
                              "expires": time.time() + 86400}])
        context.close()
    (tmp_path / "login-profile/.profile-ready").touch()

    jar, problem = auth.read_with_browser()
    assert not problem and [(c.domain, c.value) for c in jar] == [(".example.com", "secret")]
    access = auth.CookieManager().for_url("https://www.example.com/")
    assert [c.value for c in access.jar] == ["secret"]
    if sys.platform == "linux":
        # On macOS this needs someone to allow keychain access, else the browser is asked
        assert access.browser_arg
