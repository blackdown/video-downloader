"""Finding every lesson of a course, on pages laid out like real course sites."""

import json

import pytest

import core.browser_detect as browser_detect
from core.lesson_menu import numbered_lessons
from core.stream_detect import Lesson, StreamCollector


@pytest.fixture
def course(site, server, tmp_path, monkeypatch):
    if not browser_detect.HAS_PLAYWRIGHT or not browser_detect._get_real_browser_exe():
        pytest.skip("Playwright and Chrome, Edge or Chromium are needed")
    profile = tmp_path / "login-profile"
    profile.mkdir()
    (profile / ".profile-ready").touch()
    monkeypatch.setattr(browser_detect, "get_detection_profile_dir", lambda: profile)
    master = (site / "master.m3u8").read_text().replace("v", "/v").replace('"audio/', '"/audio/')
    for name in ("1.1", "1.2", "1.3", "2.1", "2.2", "3.1", "a", "b", "c", "other"):
        (site / "s" / name).mkdir(parents=True, exist_ok=True)
        (site / "s" / name / "m.m3u8").write_text(master)

    def run(pages, start, **options):
        for name, html in pages.items():
            path = site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"<html><head><title>Course</title></head><body>{html}</body></html>")
        detector = browser_detect.BrowserDetector(headless=True)
        videos = detector.detect_videos(f"{server}/{start}", timeout=6000, **options)
        return [(v.title, v.url.split("/s/")[1].split("/")[0]) for v in videos]
    return run


PLAYER = '<div style="width:700px"><video style="width:640px;height:360px"></video><span>0:00</span><span>11:13</span></div>'

# A player with a menu beside it: rows with a tick box, a title, a length and a
# Resources link, in chapters that open and close. Built by script, one chapter
# open at a time, and with class names that mean nothing.
SIDE_MENU = f"""<div style="display:flex">{PLAYER}
<div id="menu" style="width:300px"></div></div>
<div><h3>Explore the course</h3><p>Language: English</p></div>
<script>
const chapters = [['1. Basics', '1 hr 10 min', ['1.1 Making Tea', '1.2 Making Toast', '1.3 Boiling Eggs']],
                  ['2. Knife Skills', '1 hr 2 min', ['2.1 Faces', '2.2 Hands']],
                  ['3. Imagination', '40 min', ['3.1 Combining']]];
let unfolded = 0; window.touched = [];
function play(n) {{ if (window.playing != n) {{ window.playing = n; fetch('/s/' + n + '/m.m3u8');
  history.pushState({{}}, '', '?id=500&lesson_id=' + n); }} }}
function note(what) {{ fetch('/touched-' + what); }}
function draw() {{
  menu.innerHTML = chapters.map(([name, length, lessons], i) =>
    `<div><div class="x1" onclick="unfolded = unfolded == ${{i}} ? -1 : ${{i}}; draw()"><b>${{name}}</b><div>${{length}}</div></div>` +
    (unfolded == i ? '<div>' + lessons.map(l => `<div class="x2" onclick="play('${{l.split(' ')[0]}}')">
      <input type="checkbox" onclick="event.stopPropagation(); note('tick')"><div><div>${{l}}</div><div>11 min</div></div>
      <a href="#" onclick="event.stopPropagation(); note('resources')">Resources</a></div>`).join('') + '</div>' : '') + '</div>').join('');
}}
draw(); play('1.1');
</script>"""


def test_side_menu_with_folded_chapters(course, requests_seen):
    videos = course({"my-course/index.html": SIDE_MENU}, "my-course/?id=500&lesson_id=1.1")
    assert videos == [("1.1 Making Tea", "1.1"), ("1.2 Making Toast", "1.2"), ("1.3 Boiling Eggs", "1.3"),
                      ("2.1 Faces", "2.1"), ("2.2 Hands", "2.2"), ("3.1 Combining", "3.1")]
    assert not [path for _, path, _ in requests_seen if "touched" in path]


def test_menu_of_links_with_hidden_chapters(course):
    # Every lesson is a new page, and the folded chapters are there but hidden
    page = f"""<div style="display:flex">{PLAYER}<div id="menu"></div></div><script>
      const n = new URLSearchParams(location.search).get('lesson_id'); fetch('/s/' + n + '/m.m3u8');
      menu.innerHTML = [['1. Shapes', ['1.1 Lines', '1.2 Boxes']], ['2. Photos', ['2.1 Faces']]].map(([name, lessons]) =>
        `<section><button aria-expanded="${{n[0] == name[0]}}"><b>${{name}}</b><small>1 hr 2 min</small></button>
         <ul style="display:${{n[0] == name[0] ? 'block' : 'none'}}">` + lessons.map(l =>
           `<li><a href="?id=500&lesson_id=${{l.split(' ')[0]}}"><span>${{l}}</span><small>7 min</small></a>
            <a href="/files/notes.pdf">Resources</a></li>`).join('') + '</ul></section>').join('');</script>"""
    assert course({"my-course/index.html": page}, "my-course/?id=500&lesson_id=1.2") == [
        ("1.1 Lines", "1.1"), ("1.2 Boxes", "1.2"), ("2.1 Faces", "2.1")]


def test_only_this_video(course):
    assert course({"my-course/index.html": SIDE_MENU}, "my-course/?lesson_id=1.1", whole_course=False) == [("Course", "1.1")]


def test_menu_of_links_without_lengths(course, requests_seen):
    menu = """<header><a href="/course/x/account.html">Account</a><a href="/course/x/help.html">Help</a></header>
      <aside><details open><summary>Week one</summary><ul><li><a href="/course/x/a.html">Alpha</a></li>
      <li><a href="/course/x/b.html">Beta</a></li></ul></details>
      <details><summary>Week two</summary><ul><li><a href="/course/x/c.html">Gamma</a></li>
      <li><a href="/course/x/notes.pdf">Notes to print</a></li><li><a href="/course/x/logout">Leave</a></li></ul></details></aside>"""
    # Beta only loads its video once it's told to play
    pages = {f"course/x/{n}.html": f"{PLAYER}{menu}<script>fetch('/s/{n}/m.m3u8')</script>" for n in "ac"}
    pages["course/x/b.html"] = f"""{PLAYER}<button aria-label="Play video" onclick="fetch('/s/b/m.m3u8')">Go</button>{menu}"""
    assert course(pages, "course/x/a.html") == [("01 Alpha", "a"), ("02 Beta", "b"), ("03 Gamma", "c")]
    assert not [path for _, path, _ in requests_seen if any(w in path for w in ("logout", "pdf", "account", "help"))]


def test_numbered_addresses_without_a_menu(course):
    # Unknown numbers show the first lesson, as many sites do. 1.2 has no video.
    page = PLAYER + """<script>const n = new URLSearchParams(location.search).get('lesson_id');
      if (n != '1.2') fetch('/s/' + (['1.1', '1.3', '2.1'].includes(n) ? n : '1.1') + '/m.m3u8')</script>"""
    videos = course({"plain/index.html": page}, "plain/?id=500&lesson_id=1.3")
    assert videos == [("1.1 Course", "1.1"), ("1.3 Course", "1.3"), ("2.1 Course", "2.1")]


@pytest.mark.parametrize("start", ["0.1", "1.1"])
def test_numbered_addresses_from_zero(course, start):
    page = PLAYER + """<script>const n = new URLSearchParams(location.search).get('lesson_id'),
      s = {'0.1': 'a', '1.1': 'b', '1.2': 'c'}[n]; if (s) fetch('/s/' + s + '/m.m3u8')</script>"""
    assert course({"plain/index.html": page}, f"plain/?lesson_id={start}") == [
        ("0.1 Course", "a"), ("1.1 Course", "b"), ("1.2 Course", "c")]


def test_ordinary_page_is_left_alone(course):
    page = PLAYER + """<nav><a href="/">Home</a><a href="/about.html">About</a></nav>
      <div><div><a href="/shop/one.html">Another film</a><i>12:01</i></div><div><a href="/shop/two.html">One more</a><i>9:30</i></div></div>
      <script>fetch('/s/a/m.m3u8')</script>"""
    assert course({"films/this.html": page, "shop/one.html": "<script>fetch('/s/other/m.m3u8')</script>"},
                  "films/this.html") == [("Course", "a")]


@pytest.mark.parametrize("url, args, expected", [
    ("https://x.com/my-course/?id=500&lesson_id=1.3", (2, 4), "https://x.com/my-course/?id=500&lesson_id=2.4"),
    ("https://x.com/c/lesson/4/", (5, None), "https://x.com/c/lesson/5/"),
    ("https://x.com/show/episode-09?a=1", (10, None), "https://x.com/show/episode-10?a=1"),
    ("https://x.com/c?lesson=50012", None, None),
    ("https://x.com/video/2024-review", None, None),
    ("https://x.com/page/2", None, None),
])
def test_numbered_lessons(url, args, expected):
    address = numbered_lessons(url)
    assert (address(*args)[0] if address else None) == expected


def test_player_told_to_change_video():
    c = StreamCollector()
    frame = "https://player.vimeo.com/video/1"
    c.add_document(frame, "Course", referer="https://site.com/")
    c.add_response("https://player.vimeo.com/video/2/config?h=ab1", "application/json", "fetch", lambda: "",
                   lesson=Lesson(1, "1 Second"), frame_url=frame)
    c.add_response("https://www.youtube.com/youtubei/v1/player?x=1", "application/json", "fetch",
                   lambda: json.dumps({"videoDetails": {"videoId": "dQw4w9WgXcQ"}}), lesson=Lesson(2, "2 Third"),
                   frame_url="https://www.youtube.com/embed/aaaaaaaaaaa")
    first, second, third = c.finish()
    assert second.url == "https://player.vimeo.com/video/2?h=ab1" and second.referer == "https://site.com/"
    assert (first.filename, second.filename, third.filename) == (None, "1 Second", "2 Third")


@pytest.mark.parametrize("titles, expected", [
    (["1.1 Lines", "1.2 Boxes", "2.1 Hands"], ["1.1 Lines", "1.2 Boxes", "2.1 Hands"]),
    (["Lines", "Boxes"], ["01 Lines", "02 Boxes"]),
    (["1. Intro", "2. Lines", "1. Intro", "2. Boxes"], ["01 Intro", "02 Lines", "03 Intro", "04 Boxes"]),
    (["Welcome", "3 ways to draw"], ["01 Welcome", "02 3 ways to draw"]),
])
def test_titles_are_numbered(titles, expected):
    c = StreamCollector(probe=lambda *a, **k: None, master_finder=lambda *a: None)
    # Found out of order, as when the page opens part of the way through
    for n, title in sorted(enumerate(titles, 1), key=lambda item: item[0] != 2):
        c.add_response(f"https://x.com/{n}.mp4", "video/mp4", "media", lambda: "", "Page", Lesson(n, title))
    assert [v.filename for v in c.finish()] == expected


def test_same_title_in_each_chapter(course):
    # Opens part of the way through, with a different chapter unfolded
    menu = SIDE_MENU.replace("2.1 Faces", "Introduction").replace("1.1 Making Tea", "Introduction")
    menu = menu.replace("play('${{l.split(' ')[0]}}')".replace("{{", "{").replace("}}", "}"), "play('${ids[l + i]}')")
    menu = menu.replace("let unfolded = 0;", """let unfolded = 1; const ids = {'Introduction0': '1.1', '1.2 Making Toast0': '1.2',
      '1.3 Boiling Eggs0': '1.3', 'Introduction1': '2.1', '2.2 Hands1': '2.2', '3.1 Combining2': '3.1'};""").replace("play('1.1');", "play('2.1');")
    assert course({"my-course/index.html": menu}, "my-course/") == [
        ("01 Introduction", "1.1"), ("02 1.2 Making Toast", "1.2"), ("03 1.3 Boiling Eggs", "1.3"),
        ("04 Introduction", "2.1"), ("05 2.2 Hands", "2.2"), ("06 3.1 Combining", "3.1")]


def test_list_of_videos_with_no_player(course, requests_seen):
    # Cards that link to a page each. More load on scrolling, then from a button.
    # Each post waits to be played and has links to other posts.
    cards = """<header><a href="/home">Home</a></header><h1>Tutorials</h1><div id="grid"></div>
      <div style="height:900px"></div><button id="more" style="display:none" onclick="add(4); this.remove()">Load more</button><script>
      const all = [['a', 'Muscle Light', '16:21'], ['b', 'Airbrush: part II', '14:14'], ['c', 'My Studio', '1:15:14'], ['1.1', 'Oilwash', '8:28']];
      let shown = 0;
      function add(to) { for (; shown < to; shown++) { const [id, title, length] = all[shown];
        grid.insertAdjacentHTML('beforeend', `<div><div class="q"><a href="/posts/${id}?from=9"><div style="width:310px;height:175px"><span><svg></svg>${length}</span>
          <button aria-label="Play video" onclick="event.preventDefault(); fetch('/touched-play')">P</button></div></a>
          <div><a href="/posts/${id}?from=9"><span>${title}</span></a><p>Subtitle from 7:30</p>
          <div><span>November 14</span><button>114</button><a href="/posts/${id}?from=9#comments">7</a></div></div></div></div>`); } }
      add(2);
      addEventListener('scroll', () => { if (shown == 2) setTimeout(() => { add(3); more.style.display = 'block'; }, 300); });
      </script>"""
    pages = {"collection/9/index.html": cards}
    for n in ("a", "b", "c", "1.1"):
        pages[f"posts/{n}/index.html"] = f"""{PLAYER}<button aria-label="Play" onclick="fetch('/s/{n}/m.m3u8')">Go</button>
          <h3>Related</h3><div><div><a href="/posts/other/">Something else</a><i>3:21</i></div><div><a href="/posts/more/">And more</a><i>4:56</i></div></div>"""
    assert course(pages, "collection/9/") == [
        ("01 Muscle Light", "a"), ("02 Airbrush: part II", "b"), ("03 My Studio", "c"), ("04 Oilwash", "1.1")]
    assert not [path for _, path, _ in requests_seen if any(w in path for w in ("touched", "other", "more", "home"))]
