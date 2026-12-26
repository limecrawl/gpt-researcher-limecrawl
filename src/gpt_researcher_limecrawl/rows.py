"""Turns any endpoint's JSON into short, readable text with a link to the source page."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

NOISE = re.compile(
    r"(^|_)(id|ids|pk|fbid|uid|vid|uri|url|urls|slug|token|cursor|hash|key|cover|image|images|img|avatar|thumb\w*|icon|"
    r"banner|logo|pic|photo|video_info|entities|indices|typename|type|mode|symbol|version|position|width|height|format|"
    r"source|lang|status_code|sku_info_list|aspect_ratio|pinned_items|legacy_\w+)$", re.IGNORECASE)
SKIPPED = re.compile(r"^(is|has|can|should|show|enable|allow)_|^__|(Id|Url|Uri|Src|Image|Icon|Token|Hash)$|Label|_label$|_shape$")
NAMES = ("title", "ad_title", "name", "full_name", "displayName", "nickname", "page_name", "username")
LINKS = ("url", "canonical_url", "permalink", "channel", "share_url", "link")
PROFILES = {
    "tiktok": ("https://www.tiktok.com/@{}", "unique_id", "uniqueId"),
    "instagram": ("https://www.instagram.com/{}/", "username"),
    "x": ("https://x.com/{}", "screen_name", "handle"),
    "twitch": ("https://www.twitch.tv/{}", "login"),
    "bluesky": ("https://bsky.app/profile/{}", "handle"),
    "threads": ("https://www.threads.com/@{}", "username"),
    "truthsocial": ("https://truthsocial.com/@{}", "username", "acct"),
}
HOMES = {
    "tiktok": "https://www.tiktok.com", "instagram": "https://www.instagram.com", "youtube": "https://www.youtube.com",
    "reddit": "https://www.reddit.com", "facebook": "https://www.facebook.com", "pinterest": "https://www.pinterest.com",
}
MAX_TEXT = 1500
MAIN = ("full_text", "caption", "title", "ad_title", "body")  # read first, so a long row keeps what it says


def rows(data: Any, path: str, limit: int) -> list[dict[str, str]]:
    """One result per row of the main list, or one for an answer that is a single thing such as a profile."""
    platform = path.split("/")[2]
    found = _main_list(data) or [data]
    results: dict[str, dict[str, str]] = {}
    for row in found[:limit]:
        text = "\n".join(facts(row))[:MAX_TEXT]
        if not text:
            continue
        link = _link(row, path, platform)
        if link in results:  # several rows of one page are one source
            results[link]["raw_content"] += "\n\n" + text
            continue
        title = str(_first(row, NAMES) or text.splitlines()[0])[:200]
        results[link] = {"href": link, "url": link, "title": title, "body": text[:300], "raw_content": text}
    return list(results.values())


def facts(row: Any) -> list[str]:
    """`name: value` lines without ids, images, switches and repeated values."""
    lines, seen = [], set()

    def walk(value: Any, name: str) -> None:
        if isinstance(value, dict):
            for key, inner in value.items():
                if not (NOISE.search(key) or SKIPPED.search(key)):
                    walk(inner, key if key not in ("text", "count", "result", "core", "node") else name or key)
        elif isinstance(value, list):
            for inner in value[:5]:
                walk(inner, name)
        elif (shown := _shown(value, name)) and shown not in seen:
            seen.add(shown)
            lines.append(f"{name}: {shown}" if name else shown)

    walk(row, "")
    return sorted(lines, key=lambda line: line.split(":")[0] not in MAIN)


def _shown(value: Any, name: str) -> str:
    if isinstance(value, bool) or value in (None, ""):
        return ""
    if isinstance(value, int | float) or (isinstance(value, str) and value.isdigit()):
        number = float(value)
        if 1e9 < number < 1e13 and re.search(r"time|date|_at$|created|taken", name, re.IGNORECASE):
            return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC).date().isoformat()
        return "" if number > 1e14 else str(value)
    text = str(value).strip()
    return "" if re.match(r"(https?:/)?/\S*$|\{\{", text) else text


def _main_list(data: Any) -> list[Any]:
    """The longest list of objects at the top of the answer, or one level down."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    inner = [v for v in data.values() if isinstance(v, dict)]
    for level in ([data], inner):
        lists = [v for d in level for v in d.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
        # A profile also holds small lists (its links). Those are a detail when the object has its own facts.
        if lists and sum(isinstance(v, str | int) and not isinstance(v, bool) for d in level for v in d.values()) <= 8:
            return max(lists, key=len)
    return []


def _first(row: Any, names: tuple[str, ...], depth: int = 0) -> Any:
    """The nearest value under one of `names`, looking a few levels down."""
    if not isinstance(row, dict) or depth > 5:
        return None
    for name in names:
        if isinstance(row.get(name), str) and row[name].strip() and not row[name].startswith("{{"):
            return row[name].strip()
    return next((v for inner in row.values() if (v := _first(inner, names, depth + 1))), None)


def _link(row: Any, path: str, platform: str) -> str:
    home = HOMES.get(platform, "https://limecrawl.com")
    if not isinstance(row, dict):
        return home
    if path.startswith("/v1/tiktok/ads/") and row.get("id"):
        return f"https://ads.tiktok.com/business/creativecenter/topads/{row['id']}"
    for name in LINKS:
        value = row.get(name)
        if isinstance(value, str) and value.startswith("http"):
            return value.replace("http://www.youtube.com", "https://www.youtube.com")
        if isinstance(value, str) and value.startswith("/"):
            return home + value
    if isinstance(row.get("seo_url"), dict) and row["seo_url"].get("canonical_url"):
        return row["seo_url"]["canonical_url"]
    if platform in PROFILES:
        pattern, *names = PROFILES[platform]
        if name := _first(row, tuple(names)):
            return pattern.format(name)
    return home
