"""Run python3 tools/sync_google_play.py to refresh linked games before publishing."""

import json
import re
import sys
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "index.html"
PLAY = "https://play.google.com/store/apps/details?id="


def fetch(url):
    with urlopen(url, timeout=25) as response:
        return response.read()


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
        if not title or not url.startswith("https://play-lh.googleusercontent.com/"):
            raise ValueError("Missing name or unexpected icon URL")
        icon = fetch(url.split("=")[0] + "=s512-rw")
        if icon[:4] != b"RIFF" or icon[8:12] != b"WEBP" or int.from_bytes(icon[4:8], "little") + 8 != len(icon):
            raise ValueError("Incomplete or invalid WebP icon")
        return title, icon
    raise ValueError("No matching Google Play listing")


def sync_card(card):
    # Disabled buttons have no link. Keep those cards and archived listings untouched.
    link = re.search(r'<a class="store" href="' + re.escape(PLAY) + r'([\w.]+)"', card)
    if not link:
        return card
    package = link[1]
    title, icon = listing(package)
    src = f"assets/GameIcon/{package}.webp"
    # Keep the title separator off the start of a new line on small screens.
    heading = escape(title, quote=False).replace(" - ", "&nbsp;- ")
    fields = [
        (r'<img src="[^"]*"', f'<img src="{src}"'),
        (r'<h2>.*?</h2>', f'<h2>{heading}</h2>'),
        (r'aria-label="[^"]*"', f'aria-label="{escape(title)} on Google Play"'),
    ]
    for pattern, value in fields:
        card, count = re.subn(pattern, lambda _: value, card)
        if count != 1:
            raise ValueError(f"Unexpected card markup for {package}")
    path = ROOT / src
    if not path.exists() or path.read_bytes() != icon:
        path.write_bytes(icon)
    print(f"{package} → {title}")
    return card


def main():
    original = INDEX.read_text(encoding="utf-8")
    page = original
    status = 0
    for card in re.findall(r'<article class="game-card [^"]+">.*?</article>', original, re.S):
        try:
            updated = sync_card(card)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"Keeping previous card for {card.splitlines()[0]}: {error}", file=sys.stderr)
            status = 1
            continue
        page = page.replace(card, updated, 1)
    if page != original:
        INDEX.write_text(page, encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
