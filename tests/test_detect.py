"""Detect Videos: sorting a page's requests, then the same in a real browser."""

import pytest

import core.browser_detect as browser_detect
from core.downloader import VimeoDownloader
from core.media import MediaInfo
from core.stream_detect import Lesson, StreamCollector, parse_embed, stream_key

CDN = "https://cdn.example.com/a"
MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="en",URI="audio.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=1,RESOLUTION=640x360,AUDIO="a"
360.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=1920x1080,AUDIO="a"
1080.m3u8
"""
AUDIO_MASTER = '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1,CODECS="mp4a.40.2"\naudio.m3u8\n'
MEDIA = '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:4,\nseg1.mp4\n'
MPD = '<MPD><AdaptationSet {}/><Representation id="1" width="{}" height="{}"/></MPD>'
HLS = "application/vnd.apple.mpegurl"


def collector(tracks=None, masters=None):
    """tracks: what ffprobe would say about each URL, by filename."""
    def probe(url, referer, timeout):
        kind = (tracks or {}).get(url.rsplit("/", 1)[1])
        return kind and MediaInfo(video_codec="h264" if "v" in kind else None,
                                  audio_codec="aac" if "a" in kind else None)
    return StreamCollector(probe=probe, master_finder=lambda url, referer: (masters or {}).get(url))


def see(c, name, body="", content_type=HLS, resource="xhr", **kwargs):
    url = name if "://" in name else f"{CDN}/{name}"
    c.add_response(url, content_type, resource, lambda: body, **kwargs)


def test_master_is_listed_without_its_parts():
    c = collector()
    see(c, "360.m3u8", MEDIA)  # Even when a part is seen first
    see(c, "master.m3u8", MASTER, title="Lesson", referer="https://site.com/page")
    see(c, "1080.m3u8", MEDIA)
    see(c, "audio.m3u8", MEDIA)
    see(c, "seg1.mp4", content_type="video/mp4", resource="media")
    [video] = c.finish()
    assert (video.url, video.quality, video.title) == (f"{CDN}/master.m3u8", "1080p", "Lesson")
    assert video.referer == "https://site.com/page"


def test_audio_only_is_left_out():
    c = collector({"pod.m3u8": "a"})
    see(c, "podcast.m3u8", AUDIO_MASTER)
    see(c, "pod.m3u8", MEDIA)
    see(c, "a.mpd", MPD.format('contentType="audio"', 0, 0), "application/dash+xml")
    see(c, "song.mp4", content_type="audio/mp4", resource="media")
    assert c.finish() == []


def test_dash_and_direct_files():
    c = collector()
    see(c, "a.mpd", MPD.format('mimeType="video/mp4"', 1080, 1920), "application/dash+xml")
    see(c, "clip.mp4", content_type="video/mp4", resource="media")
    see(c, "chunk.mp4", content_type="video/mp4", resource="fetch")  # A segment
    assert [(v.kind, v.quality) for v in c.finish()] == [("DASH", "1080p"), ("MP4", None)]


def test_separate_tracks_are_paired():
    c = collector({"v.m3u8": "v", "a.m3u8": "a"})
    see(c, "v.m3u8", MEDIA)
    see(c, "a.m3u8", MEDIA)
    [video] = c.finish()
    assert (video.url, video.audio_url, video.video_only) == (f"{CDN}/v.m3u8", f"{CDN}/a.m3u8", False)


def test_tracks_are_not_paired_by_guesswork():
    c = collector({"v.m3u8": "v", "w.m3u8": "v", "a.m3u8": "a"})
    for name in ("v.m3u8", "w.m3u8", "a.m3u8"):
        see(c, name, MEDIA)
    assert [(v.audio_url, v.video_only) for v in c.finish()] == [(None, True)] * 2


def test_qualities_share_a_master_the_page_never_loaded():
    master = f"{CDN}/master.m3u8"
    c = collector({"v.m3u8": "v", "w.m3u8": "v"}, {f"{CDN}/v.m3u8": master, f"{CDN}/w.m3u8": master})
    see(c, "v.m3u8", MEDIA)
    see(c, "w.m3u8", MEDIA)
    assert [v.url for v in c.finish()] == [master]


def test_unreadable_playlist_is_still_offered(monkeypatch):
    monkeypatch.setattr("core.stream_detect.fetch_playlist", lambda *a: None)
    c = collector()
    c.add_response(f"{CDN}/x.m3u8", HLS, "xhr", lambda: None)
    assert len(c.finish()) == 1


def test_new_token_is_the_same_video_but_new_id_is_not():
    assert stream_key(f"{CDN}/m.m3u8?id=1&token=a&Expires=2") == stream_key(f"{CDN}/m.m3u8?token=b&id=1")
    assert stream_key(f"{CDN}/m.m3u8?id=1") != stream_key(f"{CDN}/m.m3u8?id=2")


def test_titles():
    changes = []
    c = collector()
    c._on_change = lambda v: changes.append(v.title)
    see(c, "1/m.m3u8", MASTER, title="Course")
    see(c, "2/m.m3u8", MASTER, title="Course")
    see(c, "1/m.m3u8?token=new", MASTER, lesson=Lesson(1, "Welcome"))
    see(c, "1/m.m3u8", MASTER, lesson=Lesson(2, "Something later"))
    assert [v.title for v in c.finish()] == ["Course (2)", "Welcome"]
    assert changes == ["Course", "Course (2)", "Welcome"]


def test_embeds():
    c = collector()
    c.add_document("https://player.vimeo.com/video/123?h=abc1", "Page", referer="https://site.com/")
    c.add_document("https://player.vimeo.com/video/123?h=abc1&autoplay=1", "Page")
    c.add_document("https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0", "Page")
    c.add_document("https://www.youtube.com/embed/videoseries?list=x", "Page")
    see(c, "https://x.vimeocdn.com/master.m3u8", MASTER, frame_url="https://player.vimeo.com/video/123")
    vimeo, youtube = c.finish()
    assert "h=abc1" in vimeo.url and vimeo.referer == "https://site.com/" and vimeo.filename is None
    assert youtube.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert parse_embed("https://example.com/?u=https://vimeo.com/123") is None


def test_same_name_does_not_skip_the_download(server, tmp_path):
    for height in (180, 360):
        d = VimeoDownloader(f"{server}/master.m3u8", skip_cookies=True)
        assert d.analyze()
        assert d.execute(str(tmp_path), filename="Lesson", max_height=height).ok
    assert sorted(p.name for p in tmp_path.glob("*.mp4")) == ["Lesson (2).mp4", "Lesson.mp4"]


# ---- In a real browser

PLAYER = """<script>
async function play(master) {   // What a player such as hls.js does
  const get = async u => [new URL(u, location).href, await (await fetch(u)).text()];
  const [base, text] = await get(master);
  const parts = text.split('\\n').filter(l => l && l[0] != '#');
  const audio = /URI="([^"]+)"/.exec(text);
  for (const p of [parts[0], audio && audio[1]].filter(Boolean)) await get(new URL(p, base).href);
}
</script>"""


@pytest.fixture
def detect(site, server, tmp_path, monkeypatch):
    if not browser_detect.HAS_PLAYWRIGHT or not browser_detect._get_real_browser_exe():
        pytest.skip("Playwright and Chrome, Edge or Chromium are needed")
    profile = tmp_path / "login-profile"
    profile.mkdir()
    (profile / ".profile-ready").touch()
    monkeypatch.setattr(browser_detect, "get_detection_profile_dir", lambda: profile)

    def run(name, html):
        path = site / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"<html><head><title>My page</title></head><body>{PLAYER}{html}</body></html>")
        return browser_detect.BrowserDetector(headless=True).detect_videos(f"{server}/{name}", timeout=8000)
    return run


def test_browser_page_to_finished_file(detect, server, tmp_path):
    [video] = detect("en/hls.html", "<script>play('/master.m3u8')</script>")  # /en/ must survive
    assert (video.url, video.title, video.quality) == (f"{server}/master.m3u8", "My page", "360p")
    assert video.referer == f"{server}/en/hls.html"
    d = VimeoDownloader(video.url, skip_cookies=True, referer_url=video.referer, audio_url=video.audio_url)
    assert d.analyze()
    result = d.execute(str(tmp_path / "out"), filename=video.filename)
    assert result.ok and result.has_audio and result.path.endswith("My page.mp4")


@pytest.mark.parametrize("html, kind", [
    ("<script>fetch('/dash/video.mpd')</script>", "DASH"),
    ('<video src="/clip.mp4#t=1"></video>', "MP4"),
])
def test_browser_dash_and_mp4_download(detect, tmp_path, html, kind):
    [video] = detect(f"{kind}.html", html)
    assert video.kind == kind
    d = VimeoDownloader(video.url, skip_cookies=True, referer_url=video.referer)
    assert d.analyze()
    result = d.execute(str(tmp_path / "out"), filename=video.filename)
    assert result.ok and result.has_audio, result.error


def test_browser_separate_tracks(detect, server):
    [video] = detect("tracks.html", "<script>fetch('/orphan/deep/video/index.m3u8'); fetch('/audio/index.m3u8')</script>")
    assert video.url.endswith("/orphan/deep/video/index.m3u8") and video.audio_url.endswith("/audio/index.m3u8")


def test_browser_player_in_a_frame(detect, site, server):
    (site / "player.html").write_text(f"{PLAYER}<script>play('/master.m3u8')</script>")
    elsewhere = server.replace("127.0.0.1", "localhost")
    [video] = detect("framed.html", f'<iframe src="{elsewhere}/player.html"></iframe>')
    assert video.url == f"{elsewhere}/master.m3u8" and video.referer.startswith(elsewhere)


def test_browser_starts_a_waiting_video(detect, server):
    [video] = detect("waiting.html", '<video preload="none" src="/clip.mp4"></video>')
    assert (video.url, video.kind) == (f"{server}/clip.mp4", "MP4")


def test_browser_steps_through_lessons(detect, site):
    for n in (1, 2, 3):
        (site / f"l{n}").mkdir(exist_ok=True)
        (site / f"l{n}/master.m3u8").write_text((site / "master.m3u8").read_text().replace("v", "../v"))
    videos = detect("course.html", "".join(
        f'<div class="lesson-item"><a href="#" onclick="play(\'/l{n}/master.m3u8\')">{n}<br>{name}<br>2:0{n}</a></div>'
        for n, name in ((1, "Welcome"), (2, "Colour"), (3, "Sound"))) + "<script>play('/l1/master.m3u8')</script>")
    assert [v.title for v in videos] == ["1 Welcome", "2 Colour", "3 Sound"]
