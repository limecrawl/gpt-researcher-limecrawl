"""Limecrawl retriever for GPT Researcher: public posts, comments and video transcripts from social platforms."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, zip_longest
from typing import Any
from urllib.parse import urljoin

import requests

try:
    from gpt_researcher.retrievers.base import BaseRetriever
except ImportError:  # the tests run without GPT Researcher
    BaseRetriever = object  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

DEFAULT_PLATFORMS = "reddit,youtube,tiktok"
DOMAINS = {
    "reddit": ("reddit.com",),
    "youtube": ("youtube.com", "youtu.be"),
    "tiktok": ("tiktok.com",),
    "threads": ("threads.com", "threads.net"),
    "bluesky": ("bsky.app",),
}
DEADLINE_SECONDS = 75  # one search, polling included
MAX_COMMENTS = 15
SITE_OPERATOR = re.compile(r"\bsite:(\S+)", re.IGNORECASE)


class LimecrawlSearch(BaseRetriever):
    """Searches the chosen platforms at the same time and returns text that needs no scraping."""

    requires_scraping = False

    def __init__(self, query: str, query_domains: list[str] | None = None, **_: Any) -> None:
        domains = [*(query_domains or []), *SITE_OPERATOR.findall(query)]
        self.query = SITE_OPERATOR.sub("", query).strip()
        self.platforms = _platforms(domains)
        self.api_key = os.environ.get("LIMECRAWL_API_KEY", "")
        self.base_url = os.environ.get("LIMECRAWL_BASE_URL", "https://api.limecrawl.com").rstrip("/")
        self.read_per_platform = _read_per_platform()
        self._deadline = 0.0

    def search(self, max_results: int = 7) -> list[dict[str, str]]:
        if not self.api_key:
            logger.warning("LIMECRAWL_API_KEY is not set; the limecrawl retriever returns no results.")
            return []
        if max_results <= 0 or not self.query or not self.platforms:
            return []
        self._deadline = time.monotonic() + DEADLINE_SECONDS
        with ThreadPoolExecutor(len(self.platforms)) as pool:
            found = list(pool.map(self._platform, self.platforms))
        # One result from each platform in turn, so a small limit still covers all of them.
        mixed = [item for item in chain.from_iterable(zip_longest(*found)) if item]
        return mixed[:max_results]

    def _platform(self, platform: str) -> list[dict[str, str]]:
        readers: dict[str, Callable[[], list[dict[str, str]]]] = {
            "reddit": self._reddit,
            "youtube": self._youtube,
            "tiktok": self._tiktok,
            "threads": self._threads,
            "bluesky": self._bluesky,
        }
        try:
            return readers[platform]()
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as error:
            logger.warning("Limecrawl %s search failed: %s", platform, _reason(error))
            return []

    def _get(self, path: str, **params: Any) -> dict[str, Any]:
        """One call. A slow one answers 202 with an address to read until the result is ready."""
        response = self._request(f"{self.base_url}{path}", params)
        while response.status_code == 429:  # GPT Researcher runs several searches at once
            time.sleep(_retry_after(response))
            response = self._request(f"{self.base_url}{path}", params)
        while response.status_code == 202:
            time.sleep(1.5)
            status_url = urljoin(f"{self.base_url}/", response.json()["status_url"])
            if not status_url.startswith(f"{self.base_url}/"):
                raise ValueError("unexpected status address")
            response = self._request(status_url, None)
        response.raise_for_status()
        return response.json()["data"] or {}

    def _request(self, url: str, params: dict[str, Any] | None) -> requests.Response:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise requests.Timeout("search deadline reached")
        return requests.get(
            url, params=params, headers={"x-api-key": self.api_key}, timeout=min(left, 40), allow_redirects=False
        )

    def _detail(self, path: str, url: str) -> dict[str, Any]:
        """Comments or a transcript. Without them the post itself is still a result."""
        try:
            return self._get(path, url=url)
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            logger.info("Limecrawl %s skipped: %s", path, _reason(error))
            return {}

    def _read(self, items: list[Any], one: Callable[[Any, bool], dict[str, str] | None]) -> list[dict[str, str]]:
        """Shape every item; the first `read_per_platform` also get their comments or transcript."""
        with ThreadPoolExecutor(4) as pool:
            shaped = pool.map(lambda pair: one(pair[1], pair[0] < self.read_per_platform), enumerate(items))
            return [item for item in shaped if item]

    def _reddit(self) -> list[dict[str, str]]:
        def one(post: dict[str, Any], read: bool) -> dict[str, str] | None:
            url = urljoin("https://www.reddit.com/", post["permalink"])
            text = [post.get("selftext") or ""]
            if read:
                comments = self._detail("/v1/reddit/posts/comments", url).get("comments") or []
                text += [
                    f"Comment ({c.get('score') or c.get('ups') or 0} points): {c['body']}"
                    for c in comments[:MAX_COMMENTS]
                    if c.get("body") and c.get("author") != "AutoModerator" and not c.get("stickied")
                ]
            facts = (
                f"r/{post.get('subreddit')}, {(post.get('created_at_iso') or '')[:10]}, "
                f"{post.get('score') or 0} points, {post.get('num_comments') or 0} comments"
            )
            return _result(url, post.get("title"), facts, text)

        posts = self._get("/v1/reddit/search", query=self.query, trim="true").get("posts") or []
        return self._read([p for p in posts if not p.get("over_18")][:10], one)

    def _youtube(self) -> list[dict[str, str]]:
        def one(video: dict[str, Any], read: bool) -> dict[str, str] | None:
            spoken = self._detail("/v1/youtube/videos/transcript", video["url"]) if read else {}
            text = spoken.get("transcript_only_text")
            # A search row is only a title, so a video without its transcript is no evidence.
            return _result(video["url"], video.get("title"), _views(video.get("viewCountInt")), [text]) if text else None

        videos = self._get("/v1/youtube/search", query=self.query).get("videos") or []
        return self._read(videos[: self.read_per_platform], one)

    def _tiktok(self) -> list[dict[str, str]]:
        def one(video: dict[str, Any], read: bool) -> dict[str, str] | None:
            url = f"https://www.tiktok.com/@{video['author']['uniqueId']}/video/{video['id']}"
            spoken = self._detail("/v1/tiktok/videos/transcript", url).get("transcript") if read else None
            views = (video.get("stats") or {}).get("playCount")
            return _result(url, video.get("desc"), _views(views), [f"Transcript: {spoken}" if spoken else ""])

        found = self._get("/v1/tiktok/search/keyword", query=self.query).get("search_item_list") or []
        return self._read([v for v in found if not v.get("isAd")][:10], one)

    def _threads(self) -> list[dict[str, str]]:
        def one(post: dict[str, Any], _read: bool) -> dict[str, str] | None:
            text = (post.get("caption") or {}).get("text")
            facts = f"Threads, @{post['user']['username']}, {post.get('like_count') or 0} likes"
            return _result(post["url"], None, facts, [text]) if text else None

        return self._read((self._get("/v1/threads/search", query=self.query).get("posts") or [])[:10], one)

    def _bluesky(self) -> list[dict[str, str]]:
        def one(post: dict[str, Any], _read: bool) -> dict[str, str] | None:
            record, handle = post["record"], post["author"]["handle"]
            url = f"https://bsky.app/profile/{handle}/post/{post['uri'].rsplit('/', 1)[-1]}"
            facts = f"Bluesky, @{handle}, {(record.get('createdAt') or '')[:10]}, {post.get('likeCount') or 0} likes"
            return _result(url, None, facts, [record["text"]]) if record.get("text") else None

        return self._read((self._get("/v1/bluesky/search", query=self.query, sort="top").get("posts") or [])[:10], one)


def _platforms(domains: list[str]) -> list[str]:
    chosen = [p.strip().lower() for p in os.environ.get("LIMECRAWL_PLATFORMS", DEFAULT_PLATFORMS).split(",")]
    known = list(dict.fromkeys(p for p in chosen if p in DOMAINS))
    for name in set(chosen) - set(DOMAINS) - {""}:
        logger.warning("Unknown platform in LIMECRAWL_PLATFORMS: %s", name)
    if not domains:
        return known
    hosts = [re.sub(r"^(https?://)?(www\.)?", "", d.strip(" ,").lower()).split("/")[0] for d in domains]
    return [p for p in known if any(h == d or h.endswith(f".{d}") for h in hosts for d in DOMAINS[p])]


def _read_per_platform() -> int:
    try:
        return min(max(int(os.environ.get("LIMECRAWL_READ", "1")), 0), 5)
    except ValueError:
        return 1


def _retry_after(response: requests.Response) -> float:
    try:
        return min(max(float(response.headers.get("Retry-After", 2)), 1), 30)
    except ValueError:
        return 2


def _reason(error: Exception) -> str:
    """The type and HTTP status only: a request error's message can carry the whole address."""
    response = getattr(error, "response", None)
    return type(error).__name__ if response is None else f"{type(error).__name__} {response.status_code}"


def _views(count: Any) -> str:
    return f"{count} views" if count else ""


def _result(url: str, title: str | None, facts: str, text: list[str | None]) -> dict[str, str]:
    body = "\n\n".join(part.strip() for part in [title or "", facts, *text] if part and part.strip())
    return {"href": url, "url": url, "title": (title or facts)[:200], "body": body[:300], "raw_content": body}
