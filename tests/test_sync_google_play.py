"""Exercise the daily sync offline, including consecutive runs against the same site."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from tools import sync_google_play as sync

FIRST = "com.example.first"
NEW = "com.example.new"


def detail(package, name="Puzzle", developer=sync.DEVELOPER, category="GAME_PUZZLE", state="InStock"):
    app = {
        "@type": "SoftwareApplication",
        "url": sync.PLAY + package,
        "name": name,
        "applicationCategory": category,
        "offers": [{"availability": f"https://schema.org/{state}"}],
        "image": f"https://play-lh.googleusercontent.com/{package}",
    }
    return (f'<h1>Game</h1><a href="/store/apps/dev?id={developer}">Studio</a>'
            f'<script type="application/ld+json">{json.dumps(app)}</script>').encode()


class CatalogTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.icons = root / "assets/GameIcon"
        self.icons.mkdir(parents=True)
        self.icon = next((sync.ROOT / "assets/GameIcon").glob("*.webp")).read_bytes()
        self.index = root / "index.html"
        card = sync.render(FIRST, "water", "Puzzle", f"assets/GameIcon/{FIRST}.webp", True)
        self.index.write_text(f'<div class="games">\n{sync.START}                {card}\n{sync.END}\n</div>')
        self.catalog = [FIRST]
        self.pages = {FIRST: detail(FIRST), NEW: detail(NEW)}
        mocks = patch.multiple(sync, ROOT=root, INDEX=self.index, fetch=self.fetch)
        mocks.start()
        self.addCleanup(mocks.stop)

    def fetch(self, url):
        parsed = urlsplit(url)
        if url == sync.CATALOG:
            links = "".join(f'<a href="/store/apps/details?id={p}">Game</a>' for p in self.catalog)
            return (f'<link rel="canonical" href="{sync.CATALOG}">' + links).encode()
        if parsed.hostname == "play-lh.googleusercontent.com":
            response = self.icon
        else:
            response = self.pages[parse_qs(parsed.query)["id"][0]]
        if isinstance(response, Exception):
            raise response
        return response

    def run_sync(self, status=0):
        log = io.StringIO()
        with redirect_stdout(log), redirect_stderr(log):
            result = sync.main()
        self.assertEqual(result, status, log.getvalue())
        return self.index.read_text()

    def test_add_once_and_escape_title(self):
        self.catalog.extend([NEW, NEW])
        self.pages[NEW] = detail(NEW, 'A & B <Test> "Play"')
        page = self.run_sync()
        self.assertEqual(page.count(sync.PLAY + NEW), 1)
        self.assertIn('A &amp; B &lt;Test&gt; &quot;Play&quot;', page)
        self.assertEqual((self.icons / f"{NEW}.webp").read_bytes(), self.icon)
        self.assertEqual(self.run_sync(), page)

    def test_delist_and_relist(self):
        self.catalog.append(NEW)
        self.pages[NEW] = detail(NEW, "Original")
        self.run_sync()
        self.catalog.remove(NEW)
        self.pages[NEW] = HTTPError(sync.PLAY + NEW, 404, "Not Found", {}, None)
        page = self.run_sync()
        self.assertIn("<h2>Original</h2>", page)
        self.assertIn(f"assets/GameIcon/{NEW}.webp", page)
        self.assertNotIn(sync.PLAY + NEW, page)
        self.assertRegex(page, r"<button [^>]*\bdisabled\b")
        self.assertEqual(self.run_sync(), page)
        # The detail page may return before the publisher index catches up.
        self.pages[NEW] = detail(NEW, "Updated")
        restored = self.run_sync()
        self.assertEqual(restored.count(sync.PLAY + NEW), 1)
        self.assertIn("<h2>Updated</h2>", restored)
        self.assertNotIn("<button", restored)

    def test_uncertain_results_preserve_last_good_card(self):
        page = self.run_sync()
        missing = HTTPError(sync.PLAY + FIRST, 404, "Not Found", {}, None)
        for catalog, response in [
            ([FIRST], TimeoutError()),
            ([FIRST], missing),
            ([], missing),
            ([FIRST], b"<html>Consent</html>"),
            ([FIRST], detail(NEW)),
            ([FIRST], HTTPError(sync.PLAY + FIRST, 429, "Rate limited", {}, None)),
        ]:
            with self.subTest(catalog=catalog, response=response):
                self.catalog, self.pages[FIRST] = catalog, response
                self.assertEqual(self.run_sync(sync.PARTIAL_FAILURE), page)

    def test_icon_404_is_not_a_delisting(self):
        page = self.run_sync()
        self.catalog = [NEW]
        self.pages[FIRST] = detail(FIRST, "Incomplete update")
        self.icon = HTTPError("https://play-lh.googleusercontent.com/icon", 404, "Not Found", {}, None)
        self.assertEqual(self.run_sync(sync.PARTIAL_FAILURE), page)

    def test_only_publish_released_games_by_this_developer(self):
        self.catalog.append(NEW)
        for listing in [detail(NEW, developer="999"), detail(NEW, category="TOOLS"), detail(NEW, state="PreOrder")]:
            self.pages[NEW] = listing
            self.assertNotIn(NEW, self.run_sync())
            self.assertFalse((self.icons / f"{NEW}.webp").exists())

    def test_disabled_png_card_recovers_with_store_icon(self):
        old = sync.render(NEW, "water", "Archived", "assets/GameIcon/Archived.png", False)
        self.index.write_text(self.index.read_text().replace(sync.END, old + "\n" + sync.END))
        page = self.run_sync()
        self.assertIn(f"assets/GameIcon/{NEW}.webp?v=", page)
        self.assertIn(sync.PLAY + NEW, page)
        self.assertNotIn("Archived", page)
        self.assertEqual(len(sync.cards(page)), 2)
