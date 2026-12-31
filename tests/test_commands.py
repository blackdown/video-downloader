"""Format selection, URL handling and output parsing. No network needed."""

import json
import subprocess

import pytest

from core.commands import CommandBuilder, PROGRESS_PREFIX, QUALITY_BEST, QUALITY_H264
from core.detector import VideoSource, VimeoDetector, VimeoType, WebpageScraper
from core.downloader import ProgressParser
from core.playlist import find_master
import core.playlist


def fmt(format_id, height, vcodec, acodec, ext, tbr):
    return dict(format_id=format_id, url=f"http://localhost/{format_id}", height=height,
                width=height * 16 // 9 if height else None, vcodec=vcodec, acodec=acodec,
                ext=ext, tbr=tbr, protocol="https")


FORMATS = [
    fmt("aac", None, "none", "mp4a.40.2", "m4a", 128),
    fmt("opus-hq", None, "none", "opus", "webm", 140),
    fmt("avc720", 720, "avc1.64001f", "none", "mp4", 2000),
    fmt("avc1080", 1080, "avc1.640028", "none", "mp4", 4000),
    fmt("vp9-2160", 2160, "vp09.00.51", "none", "webm", 18000),
    fmt("av1-2160", 2160, "av01.0.12M.08", "none", "mp4", 12000),
]


@pytest.mark.parametrize("quality, max_height, expected", [
    (QUALITY_BEST, None, "av1-2160+opus-hq.mkv"),
    (QUALITY_BEST, 1080, "avc1080+opus-hq.mkv"),
    (QUALITY_H264, None, "avc1080+aac.mp4"),
    (QUALITY_H264, 720, "avc720+aac.mp4"),
])
def test_quality_selection(tmp_path, quality, max_height, expected):
    info = tmp_path / "info.json"
    info.write_text(json.dumps(dict(id="x", title="t", extractor="youtube", extractor_key="Youtube",
                                    webpage_url="http://localhost/", formats=FORMATS)))
    builder = CommandBuilder("abcdefghijk", None, VimeoType.PUBLIC, source=VideoSource.YOUTUBE)
    cmd = builder.build_ytdlp_command(str(tmp_path), quality=quality, max_height=max_height)
    result = subprocess.run(
        cmd[:-1] + ["--load-info-json", str(info), "--simulate", "--print", "PICK %(format_id)s.%(ext)s"],
        capture_output=True, text=True)
    assert f"PICK {expected}" in result.stdout, result.stdout + result.stderr


def vimeo_url(url, referer=None):
    detector = VimeoDetector(url)
    video_id, video_hash = detector.parse_url()
    return CommandBuilder(video_id, video_hash, VimeoType.PUBLIC, original_url=url,
                          source=detector.source, referer_url=referer)


def test_vimeo_keeps_hash_and_embedding_page():
    embed = "https://player.vimeo.com/video/76979871?app_id=1&h=8272103f6e"
    assert vimeo_url(embed).get_url() == "https://vimeo.com/76979871/8272103f6e"
    builder = vimeo_url(embed, referer="https://example.com/lesson")
    assert builder.get_url() == "https://player.vimeo.com/video/76979871?h=8272103f6e"
    args = builder.access_args()
    assert args[args.index("--referer") + 1] == "https://example.com/lesson"
    assert vimeo_url("https://vimeo.com/76979871").get_url() == "https://vimeo.com/76979871"


def test_vimeo_hash_survives_html_escaping():
    html = '<iframe src="https://player.vimeo.com/video/76979871?app_id=1&amp;h=8272103f6e"></iframe>'
    url, _ = WebpageScraper("https://example.com")._scan_html(html)[0]
    assert VimeoDetector(url).parse_url() == ("76979871", "8272103f6e")


def test_stream_names_do_not_collide():
    builder = CommandBuilder("x", None, VimeoType.PUBLIC, original_url="http://a/x.m3u8",
                             source=VideoSource.DIRECT_STREAM)
    assert len({builder.default_basename() for _ in range(20)}) == 20


def test_native_hls_progress_has_speed_and_eta():
    parser = ProgressParser()
    assert parser.parse_line(
        "[download]  45.2% of ~  98.50MiB at    5.00MiB/s ETA 00:10 (frag 9/20)")
    assert (parser.percent, parser.speed, parser.eta) == (45.2, "5.00MiB/s", "00:10")


def test_template_progress_with_unknown_values():
    parser = ProgressParser()
    assert parser.parse_line(PROGRESS_PREFIX + "1024|NA|NA|5|10|Unknown B/s|Unknown|a|b")
    assert (parser.percent, parser.speed, parser.eta) == (50.0, "", "")


def test_speed_is_in_megabits():
    parser = ProgressParser()
    parser.parse_line(PROGRESS_PREFIX + "1|2|NA|5|10|5000000.0|00:10|a")
    assert parser.speed == "40 Mbit/s"
    parser.parse_line(PROGRESS_PREFIX + "1|2|NA|5|10|250000|00:10|a")
    assert parser.speed == "2.0 Mbit/s"


@pytest.mark.parametrize("options, connections, rate", [
    ({}, "4", None), ({"fast": True}, "16", None),
    # A limit applies to each connection, so there must only be one
    ({"speed_limit": 20}, "1", "2500000"), ({"speed_limit": 20, "fast": True}, "1", "2500000"),
])
def test_share_of_the_connection(options, connections, rate):
    builder = CommandBuilder("1", None, VimeoType.PUBLIC)
    cmd = builder.build_ytdlp_command(**options)
    assert cmd[cmd.index("-N") + 1] == connections
    assert (cmd[cmd.index("--limit-rate") + 1] if "--limit-rate" in cmd else None) == rate


def test_unrelated_master_is_not_used(monkeypatch):
    """A master next door only counts if it lists the rendition we were given."""
    master = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="a",URI="a.m3u8"\n'
              '#EXT-X-STREAM-INF:BANDWIDTH=1\n{}\n')
    monkeypatch.setattr(core.playlist, "fetch_playlist",
                        lambda url, referer=None: master.format("other/video.m3u8"))
    assert find_master("https://cdn.example.com/x/video.m3u8") is None
    monkeypatch.setattr(core.playlist, "fetch_playlist",
                        lambda url, referer=None: master.format("video.m3u8?token=2"))
    assert find_master("https://cdn.example.com/x/video.m3u8?token=1") \
        == "https://cdn.example.com/x/master.m3u8?token=1"
