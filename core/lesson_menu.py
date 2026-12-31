"""
Find the menu of lessons on a course page.

Course sites all build their menus differently, so this looks for the shape of
one: rows with a title and a length ("11 min", "4:32"), or failing that a set of
links to neighbouring pages. That part runs inside the page.

A page with no player of its own can also be a list of videos, such as a
collection of posts, where each has a page to itself.

For pages without a menu, it can also count through numbered lesson addresses.
"""

import re
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple


@dataclass
class MenuEntry:
    """A row in the menu: a lesson, or the heading of a group of them."""
    index: int                 # Finds the row again: [data-vdl="index"]
    key: str                   # The same each time the menu is read
    title: str
    href: Optional[str]        # Its own page, if it has one
    visible: bool
    current: bool              # The menu marks it as the one showing
    heading: bool = False      # Known to open and close a group


def read_menu(page, allow_listing: bool = False) -> List[MenuEntry]:
    """
    Every row in the page's lesson menu, or an empty list if it has none.

    With allow_listing, a list of videos elsewhere on the site counts too if the
    page has no player. Otherwise they are taken for suggestions.
    """
    return [MenuEntry(**entry) for entry in page.evaluate(READ_MENU, allow_listing)]


def load_whole_page(page) -> bool:
    """Scroll down and press any "Load more" button. True if there was somewhere to go."""
    return page.evaluate(LOAD_MORE)


LOAD_MORE = r"""() => {
  const before = scrollY;
  // The list may scroll inside a panel of its own
  const panels = [...document.querySelectorAll('main, div, section, ul')].filter(e =>
    e.scrollHeight > e.clientHeight + 50 && e.clientHeight > 300 && /auto|scroll/.test(getComputedStyle(e).overflowY));
  let moved = false;
  for (const e of panels) { const y = e.scrollTop; e.scrollTop = e.scrollHeight; moved = moved || e.scrollTop > y; }
  scrollTo(0, document.documentElement.scrollHeight);
  const more = [...document.querySelectorAll('button, [role="button"]')].find(e =>
    /^(?:load|show|see|view) more(?: (?:posts|videos|episodes|lessons|results))?$/i.test((e.textContent || '').trim())
    && e.getBoundingClientRect().height > 1 && !e.disabled && !e.closest('article, li'));
  if (more) more.click();
  return moved || scrollY > before || !!more;
}"""


READ_MENU = r"""(allowListing) => {
  const TIME = String.raw`(?:(?:\d{1,2}:)?\d{1,3}:\d{2}|\d+\s*(?:h|hrs?|hours?)(?:\s*\d+\s*(?:m|mins?|minutes?))?|\d+\s*(?:m|mins?|minutes?)(?:\s*\d+\s*(?:s|secs?|seconds?))?|\d+\s*(?:secs?|seconds?))`;
  const LENGTH = new RegExp(String.raw`^(?:video|lesson|lecture|duration)?[\s\W]*${TIME}\.?[\s\W]*$`, 'i');
  const ENDS_WITH_LENGTH = new RegExp(String.raw`[\s(\[|·–-]+${TIME}[)\]]?$`, 'i');
  // Things found in or near a menu that aren't lessons. Some would change the person's account.
  const NOT_A_TITLE = /^(?:mark\b.*|(?:not )?(?:completed?|started|watched)|incomplete|in progress|play|pause|mute|unmute|settings|speed|captions?|locked|preview|free|new|video|lesson|lecture|resources?|downloads?|attachments?|transcripts?|notes?|next|previous|back|log ?(?:in|out)|sign ?(?:in|out|up)|delete|remove|buy|checkout|share|save|like|reply|report)$/i;
  const NOT_A_PAGE = /\.(?:pdf|zip|docx?|pptx?|xlsx?|jpe?g|png|psd|mp3)$|\/(?:log|sign)-?(?:out|off)\b|\/(?:cart|checkout|delete|unsubscribe)\b/i;

  document.querySelectorAll('[data-vdl]').forEach(e => e.removeAttribute('data-vdl'));
  const text = e => (e.textContent || '').replace(/\s+/g, ' ').trim();
  const visible = e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && getComputedStyle(e).visibility != 'hidden'; };
  let players = [...document.querySelectorAll('video, iframe')].filter(e => {
    const r = e.getBoundingClientRect(); return r.width > 200 && r.height > 100; });
  if (players.length > 2) players = [];   // Previews in a list of videos
  const listing = allowListing && !players.length;
  const hasPlayer = e => players.some(p => e.contains(p));
  const edge = e => !e || e == document.body || e == document.documentElement;
  const shape = e => { const s = []; for (; !edge(e); e = e.parentElement) s.push(e.tagName); return s.join('<'); };
  const here = new URL(location.href);
  const samePage = u => u.origin + u.pathname + u.search == here.origin + here.pathname + here.search;

  // The title in a row, and the element to click for it
  const describe = row => {
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    let number = '', node;
    const hasLink = !!row.closest('a[href]') || !!row.querySelector('a[href]:not([href^="#"])');
    while ((node = walker.nextNode())) {
      if (/^(?:SCRIPT|STYLE|SVG|NOSCRIPT)$/i.test(node.parentElement.tagName)) continue;
      let t = node.textContent.replace(/\s+/g, ' ').trim();
      if (!t || LENGTH.test(t)) continue;
      // Where rows are links, any buttons in them are for something else
      if (hasLink && node.parentElement.closest('button')) continue;
      if (/^\d+(?:\.\d+)*[.):]?$/.test(t)) { number = t + ' '; continue; }
      t = t.replace(ENDS_WITH_LENGTH, '').trim();
      if (!/\p{L}/u.test(t) || NOT_A_TITLE.test(t)) continue;
      const element = node.parentElement;
      // Some designs lay an empty link over the whole row
      const links = [...row.querySelectorAll('a[href]')];
      const link = element.closest('a[href]') || links.find(a => !text(a) || LENGTH.test(text(a)));
      let href = null;
      if (link) {
        let url; try { url = new URL(link.href); } catch { return null; }
        const click = link.getAttribute('href').trim();
        if (/^https?:$/.test(url.protocol) && !/^#(?!\/|!)/.test(click)) {
          if (url.hostname != here.hostname || NOT_A_PAGE.test(url.pathname)) return null;
          // A link that only changes the #fragment is really a button
          if (!samePage(url) || !url.hash || /^#[\/!]/.test(url.hash)) href = url.href;
        }
      }
      const marked = e => e && (e.getAttribute('aria-current') || e.getAttribute('aria-selected') == 'true'
        || /(?:^|[\s_-])(?:active|current|selected|playing)(?:$|[\s_-])/i.test(e.getAttribute('class') || ''));
      const toggle = element.closest('[aria-expanded], summary');
      return {
        row, element: link && !link.contains(element) ? link : element, href,
        title: (number + t).slice(0, 120),
        current: !!(marked(row) || marked(element) || marked(link) || (href && samePage(new URL(href)))),
        heading: !!(toggle && (row.contains(toggle) || toggle.contains(row)) && !href),
      };
    }
    return null;
  };

  const biggestGroup = rows => {
    const groups = new Map();
    for (const r of rows) { const s = shape(r.row); groups.set(s, [...(groups.get(s) || []), r]); }
    const folder = here.pathname.replace(/[^/]*$/, '');
    const near = r => r.current || (r.href && folder.length > 1 && new URL(r.href).pathname.startsWith(folder));
    // Links to somewhere quite different are suggestions, not lessons
    return [...groups.values()].filter(g => g.length > 1 && (listing || g.some(r => !r.href || near(r))))
      .sort((a, b) => b.length * (b.some(near) ? 3 : 1) - a.length * (a.some(near) ? 3 : 1))[0] || [];
  };

  // The whole menu around some rows: as much of the page as doesn't include the player
  const menuAround = rows => {
    let e = rows[0].row.parentElement;
    while (!edge(e) && !rows.every(r => e.contains(r.row))) e = e.parentElement;
    for (let i = 0; !edge(e.parentElement) && !hasPlayer(e.parentElement) && (players.length || i < 2); i++) e = e.parentElement;
    return e;
  };

  // 1. Rows with a length
  const isLength = e => { const t = text(e); return t.length <= 28 && LENGTH.test(t); };
  let lengths = [...document.body.querySelectorAll('*')].filter(e =>
    !/^(?:SCRIPT|STYLE|OPTION|NOSCRIPT)$/.test(e.tagName) && e.childElementCount <= 4
    && (isLength(e) ? ![...e.children].some(isLength)
        : !e.childElementCount && text(e).length < 200 && ENDS_WITH_LENGTH.test(text(e))));
  const rowOf = e => {
    const others = p => lengths.some(o => o != e && !e.contains(o) && !o.contains(e) && p.contains(o));
    while (!edge(e.parentElement) && e.parentElement.tagName != 'MAIN' && !others(e.parentElement)
           && !hasPlayer(e.parentElement) && text(e.parentElement).length < 300) e = e.parentElement;
    return e;
  };
  const timed = lengths.map(rowOf).map(describe).filter(Boolean);
  let rows = biggestGroup(timed), menu = null;
  if (rows.length) {
    menu = menuAround(rows);
    rows = timed.filter(r => menu.contains(r.row));   // Bring in the headings and other groups
  }

  // 2. Names that sites commonly give their lessons
  if (!rows.length) {
    for (const s of ['session-item', 'lesson-item', 'chapter-item', 'playlist-item', 'curriculum-item', 'lecture-item']) {
      const items = [...document.querySelectorAll(`[class*="${s}"]`)].filter(e => !e.querySelector(`[class*="${s}"]`));
      const outer = items.map(e => { while (e.parentElement.closest(`[class*="${s}"]`)) e = e.parentElement.closest(`[class*="${s}"]`); return e; });
      rows = [...new Set(outer)].map(describe).filter(Boolean);
      if (rows.length > 1) { menu = menuAround(rows); break; }
      rows = [];
    }
  }

  // 3. Links to pages beside or below this one
  if (!rows.length) {
    const folder = here.pathname.replace(/[^/]*$/, ''), below = here.pathname.replace(/\/?$/, '/');
    const links = [...document.querySelectorAll('a[href]')]
      .filter(a => !a.closest('header, footer, [role="banner"], [class*="breadcrumb" i], [class*="pagination" i]'))
      .map(describe).filter(r => r && r.href);
    const related = links.filter(r => { const u = new URL(r.href);
      return u.pathname == here.pathname ? u.search != '' || samePage(u) : u.pathname.startsWith(folder); });
    const group = biggestGroup(related);
    const under = group.filter(r => new URL(r.href).pathname.startsWith(below) && !samePage(new URL(r.href)));
    if (group.some(r => samePage(new URL(r.href)))) rows = group;
    else if (below.length > 1 && under.length > 1) rows = under;
    if (rows.length) menu = menuAround(rows);
  }

  const headings = [];

  // Group headings that have no length of their own
  if (menu && rows.length) {
    for (const e of menu.querySelectorAll('[aria-expanded], summary, [class*="accordion" i][class*="head" i], [class*="section" i][class*="head" i], [class*="chapter" i][class*="head" i]')) {
      if (e.closest('a[href]:not([href^="#"])') || rows.some(r => e.contains(r.row) || r.row.contains(e))) continue;
      const r = describe(e);
      if (r && !r.href) headings.push({ ...r, heading: true });
    }
  }

  // In the order they're shown. A row's key includes the shallower row above it,
  // so that chapters can each have an "Introduction".
  const depth = e => { let n = 0; for (; !edge(e); e = e.parentElement) n++; return n; };
  const seen = new Map(), used = new Set(), above = [], entries = [];
  const items = [...rows, ...headings].sort((a, b) =>
    a.element.compareDocumentPosition(b.element) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
  for (const r of items) {
    if (used.has(r.element)) continue;
    used.add(r.element);
    const level = depth(r.element);
    while (above.length && above[above.length - 1].level >= level) above.pop();
    const name = r.href ? r.href.replace(/#$/, '') : [...above.map(a => a.title), r.title].join(' > ');
    above.push({ level, title: r.title });
    if (r.href && seen.has(name)) continue;
    seen.set(name, (seen.get(name) || 0) + 1);
    r.element.setAttribute('data-vdl', entries.length);
    entries.push({ index: entries.length, key: `${name}|${seen.get(name)}`, title: r.title, href: r.href,
                   visible: visible(r.element), current: r.current, heading: r.heading });
  }
  return entries;
}"""


# A small number in an address that says it's a lesson, such as lesson_id=1.3,
# /lesson/4 or episode-12. Long numbers are database ids, which can't be counted.
NUMBERED = re.compile(
    r"(?P<before>[?&/](?:[\w-]*[_-])?(?:lesson|lecture|chapter|episode|part|unit|module|session|class|video)s?"
    r"(?:[_-]?(?:id|no|num|number))?[=/_-])(?P<number>\d{1,3}(?:[.-]\d{1,3})?)(?=$|[&#/?])", re.IGNORECASE)


def numbered_lessons(url: str) -> Optional[Callable[[int, Optional[int]], Tuple[str, str]]]:
    """
    For an address with a lesson number in it, a function giving any other lesson.

    The function takes (chapter, lesson), or (lesson, None) where there are no
    chapters, and returns the address and the number as text. It has the
    attributes "chapters" and "current". Returns None for any other address.
    """
    match = None
    for match in NUMBERED.finditer(url):
        pass  # The last one is the most specific
    if not match:
        return None
    parts = re.split(r"([.-])", match["number"])
    separator = parts[1] if len(parts) == 3 else None

    def address(first: int, second: Optional[int] = None) -> Tuple[str, str]:
        number = f"{first}{separator}{second}" if separator else str(first).zfill(
            len(parts[0]) if parts[0].startswith("0") else 1)
        return url[:match.start("number")] + number + url[match.end("number"):], number

    address.chapters = separator is not None
    address.current = match["number"]
    return address
