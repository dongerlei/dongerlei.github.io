"""Run python3 tools/sync_google_play.py to refresh linked games before publishing."""

import json
import re
import sys
import time
from hashlib import sha256
from html import escape
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
PLAY = "https://play.google.com/store/apps/details?id="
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


def listing(package):
    page = fetch(f"{PLAY}{package}&hl=en&gl=US").decode("utf-8")
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        app = json.loads(block)
        if not isinstance(app, dict) or app.get("@type") != "SoftwareApplication":
            continue
        if parse_qs(urlsplit(app["url"]).query).get("id") != [package]:
            continue
        title = app["name"].strip()
        url = app["image"]
        if not title or len(title) > 100 or not url.startswith("https://play-lh.googleusercontent.com/"):
            raise ValueError("Missing name or unexpected icon URL")
        icon = fetch(url.split("=")[0] + "=s512-rw")
        return title, icon
    raise ValueError("No matching Google Play listing")


def sync_card(card, package):
    title, icon = listing(package)
    src = f"assets/GameIcon/{package}.webp"
    path = ROOT / src
    content = image_content(icon)
    previous = path.read_bytes() if path.exists() else None
    if previous and content == image_content(previous):
        icon = previous
    # Changing the icon must also refresh browsers that cached its previous URL.
    version = sha256(icon).hexdigest()[:12]
    # Keep the title separator off the start of a new line on small screens.
    heading = escape(title, quote=False).replace(" - ", "&nbsp;- ")
    fields = [
        (r'<img src="[^"]*"', f'<img src="{src}?v={version}"'),
        (r'<h2>.*?</h2>', f'<h2>{heading}</h2>'),
        (r'aria-label="[^"]*"', f'aria-label="{escape(title)} on Google Play"'),
    ]
    for pattern, value in fields:
        card, count = re.subn(pattern, lambda _: value, card)
        if count != 1:
            raise ValueError(f"Unexpected card markup for {package}")
    if previous != icon:
        path.write_bytes(icon)
    print(f"{package} → {title}")
    return card


def main():
    original = INDEX.read_text(encoding="utf-8")
    page = original
    status = 0
    active = 0
    for card in re.findall(r'<!--.*?-->|<article class="game-card [^"]+">.*?</article>', original, re.S):
        if card.startswith("<!--") or "<button " in card and " disabled" in card:
            continue
        link = re.search(r'<a class="store" href="' + re.escape(PLAY) + r'([\w.]+)"', card)
        if not link:
            raise ValueError("Unexpected game card without a Google Play link")
        active += 1
        try:
            updated = sync_card(card, link[1])
        except (OSError, IncompleteRead, ValueError, KeyError, TypeError) as error:
            print(f"Keeping previous card for {link[1]}: {error}", file=sys.stderr)
            status = PARTIAL_FAILURE
            continue
        page = page.replace(card, updated, 1)
    if not active:
        raise ValueError("No active game cards found")
    if page != original:
        INDEX.write_text(page, encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
