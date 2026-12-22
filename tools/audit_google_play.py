"""Compare the deployed game cards with Google Play and print a monthly report."""

import os
import re
import sys
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape, unescape
from http.client import IncompleteRead

from sync_google_play import INDEX, PARTIAL_FAILURE, PLAY, ROOT, fetch, image_content, listing

SITE = "https://simplefun.site/"
BEIJING = timezone(timedelta(hours=8))


def cards(page):
    """Identify cards independently of their links so swapped destinations are caught."""
    page = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    result = {}
    for key, body in re.findall(r'<article class="game-card ([\w-]+)">(.*?)</article>', page, re.S):
        if key in result:
            raise ValueError(f"Duplicate game card: {key}")
        result[key] = body
    if not result:
        raise ValueError("No game cards found")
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


def audit(expected, live):
    icon_url = SITE + source(live)
    icon = fetch(icon_url)
    disabled = re.search(r'<button [^>]*\bdisabled\b[^>]*>', expected)
    if disabled:
        name = title(expected)
        original = (ROOT / source(expected).split("?")[0]).read_bytes()
        icon_ok = icon == original
        link_ok = bool(re.search(r'<button [^>]*\bdisabled\b[^>]*>', live)) and "<a " not in live
        target = "保持禁用"
    else:
        package = field(r'<a class="store" href="' + re.escape(PLAY) + r'([\w.]+)"', expected)
        name, reference = listing(package)
        icon_ok = image_content(icon) == image_content(reference)
        link_ok = re.findall(r'<a [^>]*href="([^"]*)"', live) == [PLAY + package]
        target = f"[Google Play]({PLAY}{package})"

    name_ok = title(live) == " ".join(name.split())
    label = escape(title(live)).replace("|", "&#124;")
    digest = sha256(icon).hexdigest()[:12]
    print(f"| {label} | {'一致' if name_ok else '不一致'} "
          f"| [{'一致' if icon_ok else '不一致'} · {digest}]({icon_url}) "
          f"| {target if link_ok else '异常'} |")
    return name_ok and icon_ok and link_ok


def main():
    now = datetime.now(BEIJING)
    expected = cards(INDEX.read_text(encoding="utf-8"))
    live = cards(fetch(SITE + f"?audit={now.timestamp():.0f}").decode("utf-8"))
    if live.keys() != expected.keys():
        raise ValueError("Published game cards differ from the repository")

    print(f"# Google Play 月度巡检 · {now:%Y-%m}\n")
    print(f"北京时间 {now:%Y-%m-%d %H:%M} · [线上首页]({SITE}) · 美国区英文商店\n")
    print("| 官网名称 | 名称核对 | 图标核对及文件摘要 | 下载入口 |")
    print("| --- | --- | --- | --- |")
    passed = 0
    for key, card in expected.items():
        try:
            passed += audit(card, live[key])
        except (OSError, IncompleteRead, ValueError, TypeError, KeyError) as error:
            print(f"Unable to audit {key}: {error}", file=sys.stderr)
            print(f"| {key} | 无法完成核对 | 详见运行记录 | 未确认 |")
    print(f"\n{passed}/{len(expected)} 款通过。已禁用游戏仅与仓库中的名称、图标及禁用状态核对。")
    if os.getenv("GITHUB_RUN_ID"):
        repo = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}"
        print(f"\n[查看运行记录]({repo}/actions/runs/{os.environ['GITHUB_RUN_ID']})")
    return 0 if passed == len(expected) else PARTIAL_FAILURE


if __name__ == "__main__":
    raise SystemExit(main())
