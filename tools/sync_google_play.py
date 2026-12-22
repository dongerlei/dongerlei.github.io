"""Discover the developer's games and refresh every card, including disabled ones."""

import json
import re
import sys
import time
from hashlib import sha256
from html import escape, unescape
from html.parser import HTMLParser
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
PLAY = "https://play.google.com/store/apps/details?id="
DEVELOPER = "5419752395593458363"
CATALOG = f"https://play.google.com/store/apps/dev?id={DEVELOPER}&hl=en&gl=US"
PACKAGE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+"
START = "                <!-- games:start -->\n"
END = "                <!-- games:end -->"
PARTIAL_FAILURE = 3  # The workflow can still publish other valid listings.


def fetch(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=18) as response:
                return response.read()
        except (OSError, IncompleteRead) as error:
            if isinstance(error, HTTPError) and error.code < 500 and error.code not in (408, 429):
                raise
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))


def image_content(icon):
    """Compare WebP image data without metadata such as CDN-generated EXIF."""
    if icon[:4] != b"RIFF" or icon[8:12] != b"WEBP" or int.from_bytes(icon[4:8], "little") + 8 != len(icon):
        raise ValueError("Incomplete or invalid WebP icon")
    chunks = []
    offset = 12
    while offset < len(icon):
        kind = icon[offset:offset+4]
        size = int.from_bytes(icon[offset+4:offset+8], "little")
        end = offset + 8 + size
        if end > len(icon):
            raise ValueError("Truncated WebP chunk")
        if kind in (b"ICCP", b"ALPH", b"VP8L", b"VP8 "):
            chunks.append(icon[offset:end])
        offset = end + size % 2
    if not any(chunk[:4] in (b"VP8L", b"VP8 ") and len(chunk) > 18 for chunk in chunks):
        raise ValueError("Missing WebP image data")
    return chunks


class Unavailable(Exception):
    """The detail page explicitly indicates that the game is unavailable."""


class OutsideCatalog(ValueError):
    """An app that is not a released game from this publisher."""


def play_id(href, path):
    url = urlsplit(urljoin("https://play.google.com/", href))
    if url.scheme == "https" and url.netloc == "play.google.com" and url.path == path:
        ids = parse_qs(url.query).get("id", [])
        if len(ids) == 1:
            return ids[0]
    return None


class PlayPage(HTMLParser):
    """Read real store links, ignoring scripts and embedded recommendations."""

    def __init__(self, page):
        super().__init__()
        self.canonical = None
        self.packages = {}
        self.seen_heading = False
        self.after_heading = False
        self.publisher = None
        self.feed(page)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "h1" and not self.seen_heading:
            self.seen_heading = True
            self.after_heading = True
        if tag not in ("a", "link"):
            return
        attrs = dict(attrs)
        href = attrs.get("href")
        if not href:
            return
        if tag == "link":
            if attrs.get("rel") == "canonical":
                self.canonical = play_id(href, "/store/apps/dev")
            return
        # On detail pages the first link below the game name identifies its owner.
        if self.after_heading:
            self.publisher = play_id(href, "/store/apps/dev")
            self.after_heading = False
        package = play_id(href, "/store/apps/details")
        if package and re.fullmatch(PACKAGE, package):
            self.packages[package] = None


def developer_packages():
    catalog = PlayPage(fetch(CATALOG).decode("utf-8"))
    if catalog.canonical != DEVELOPER or not catalog.packages:
        raise ValueError("Missing or unrecognized Google Play developer catalog")
    return list(catalog.packages)


def listing(package):
    # An icon CDN error must never be mistaken for a delisted game.
    try:
        page = fetch(f"{PLAY}{package}&hl=en&gl=US").decode("utf-8")
    except HTTPError as error:
        if error.code in (404, 410):
            raise Unavailable(f"HTTP {error.code}") from error
        raise
    publisher = PlayPage(page).publisher
    if not publisher:
        raise ValueError("Cannot verify developer")
    if publisher != DEVELOPER:
        raise OutsideCatalog("Different developer")
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        app = json.loads(block)
        if not isinstance(app, dict) or app.get("@type") != "SoftwareApplication":
            continue
        details = urlsplit(app["url"])
        if (details.scheme != "https" or details.netloc != "play.google.com"
                or not re.fullmatch(r"/store/apps/details(?:/[^/]*)?", details.path)
                or parse_qs(details.query).get("id") != [package]):
            continue
        if not app["applicationCategory"].startswith("GAME_"):
            raise OutsideCatalog("Not a game")
        offers = app["offers"]
        if isinstance(offers, dict):
            offers = [offers]
        states = {offer["availability"].rsplit("/", 1)[-1] for offer in offers}
        if "InStock" not in states:
            if states and states <= {"Discontinued", "OutOfStock"}:
                raise Unavailable("No longer in stock")
            if states and states <= {"PreOrder", "PreSale"}:
                raise OutsideCatalog("Not released yet")
            raise ValueError("No confirmed release on Google Play")
        title = " ".join(app["name"].split())
        url = app["image"]
        if not title or len(title) > 100 or not url.startswith("https://play-lh.googleusercontent.com/"):
            raise ValueError("Missing name or unexpected icon URL")
        icon = fetch(url.split("=")[0] + "=s512-rw")
        return title, icon
    raise ValueError("No matching Google Play listing")


def save_icon(package, icon):
    src = f"assets/GameIcon/{package}.webp"
    path = ROOT / src
    content = image_content(icon)
    previous = path.read_bytes() if path.exists() else None
    if previous and content == image_content(previous):
        icon = previous
    else:
        path.write_bytes(icon)
    return f"{src}?v={sha256(icon).hexdigest()[:12]}"


CARD = re.compile(
    rf'<article class="game-card ([\w-]+)" data-package="({PACKAGE})">.*?</article>', re.S
)


def cards(page):
    """Use the package as a persistent key, independently of the download link."""
    if page.count(START) != 1 or page.count(END) != 1:
        raise ValueError("Expected a single managed games section")
    section, separator, _ = page.split(START)[1].partition(END)
    if not separator:
        raise ValueError("Invalid games section boundaries")
    result = {}
    for match in CARD.finditer(section):
        package = match[2]
        if package in result:
            raise ValueError(f"Duplicate package: {package}")
        result[package] = match[0]
    if not result or CARD.sub("", section).strip():
        raise ValueError("Unrecognized game cards, refusing to overwrite")
    return result


def field(pattern, card):
    matches = re.findall(pattern, card)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one match for {pattern}")
    return unescape(matches[0])


def title(card):
    return " ".join(field(r"<h2>([^<]+)</h2>", card).split())


def source(card):
    return field(r'<img src="(assets/GameIcon/[\w.-]+(?:\?v=[a-f0-9]+)?)"', card)


def render(package, theme, name, src, available):
    heading = escape(name, quote=False).replace(" - ", "&nbsp;- ")
    if available:
        control = (f'<a class="store" href="{PLAY}{package}"\n'
                   f'                       aria-label="{escape(name)} on Google Play">Google Play</a>')
    else:
        control = ('<button class="store" type="button" disabled\n'
                   f'                            aria-label="{escape(name)} is unavailable on Google Play">Unavailable</button>')
    return f'''<article class="game-card {theme}" data-package="{package}">
                    <div class="art">
                        <img src="{src}" alt="" width="512" height="512" />
                    </div>
                    <h2>{heading}</h2>
                    {control}
                </article>'''


ERRORS = (OSError, IncompleteRead, ValueError, KeyError, TypeError, AttributeError)
THEMES = ("water", "ball", "star", "jewel", "wood", "classic")


def main():
    original = INDEX.read_text(encoding="utf-8")
    games = cards(original)
    status = 0
    try:
        discovered = developer_packages()
    except ERRORS as error:
        print(f"Skipping discovery and removals: {error}", file=sys.stderr)
        discovered = []
        status = PARTIAL_FAILURE

    # Preserve the established order and check disabled packages even if Google
    # hasn't added them back to the developer page yet.
    for package in dict.fromkeys([*games, *discovered]):
        previous = games.get(package)
        theme = CARD.match(previous)[1] if previous else THEMES[len(games) % len(THEMES)]
        try:
            name, icon = listing(package)
            src = save_icon(package, icon)
        except Unavailable as error:
            if discovered and package not in discovered and previous:
                games[package] = render(package, theme, title(previous), source(previous), False)
                print(f"{package} unavailable ({error}), preserving name and icon")
            elif package in discovered:
                print(f"Conflicting Play results for {package}: {error}", file=sys.stderr)
                status = PARTIAL_FAILURE
            continue
        except ERRORS as error:
            if previous is None and isinstance(error, OutsideCatalog):
                print(f"Ignoring {package}: {error}")
                continue
            print(f"Skipping update for {package}: {error}", file=sys.stderr)
            status = PARTIAL_FAILURE
            continue
        games[package] = render(package, theme, name, src, True)
        print(f"{package} → {name}")

    ordered = sorted(games.values(), key=lambda card: "<button " in card)
    section = "\n\n".join("                " + card for card in ordered)
    page = original.split(START)[0] + START + section + "\n" + END + original.split(END)[1]
    if page != original:
        INDEX.write_text(page, encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
