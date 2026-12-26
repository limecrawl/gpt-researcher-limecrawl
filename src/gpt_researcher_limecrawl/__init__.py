"""Limecrawl retriever for GPT Researcher: public data from social, video, shopping, ad and search platforms."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from itertools import chain, zip_longest
from typing import Any
from urllib.parse import urljoin

import requests

from . import rows, tools

try:
    from gpt_researcher.retrievers.base import BaseRetriever
except ImportError:  # the tests run without GPT Researcher
    BaseRetriever = object  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

DEFAULT_PLATFORMS = "reddit,youtube,tiktok"  # when the LLM cannot choose
DOMAINS = {
    "reddit": ("reddit.com",),
    "youtube": ("youtube.com", "youtu.be"),
    "tiktok": ("tiktok.com",),
    "threads": ("threads.com", "threads.net"),
    "bluesky": ("bsky.app",),
    "instagram": ("instagram.com",),
    "facebook": ("facebook.com",),
    "x": ("x.com", "twitter.com"),
    "pinterest": ("pinterest.com",),
    "twitch": ("twitch.tv",),
    "truthsocial": ("truthsocial.com",),
}
# Searches with a reader of their own, which also reads comments or transcripts.
READERS = {
    "/v1/reddit/search": "reddit",
    "/v1/youtube/search": "youtube",
    "/v1/tiktok/search/keyword": "tiktok",
    "/v1/threads/search": "threads",
    "/v1/bluesky/search": "bluesky",
}
READS_MORE = {"reddit", "youtube", "tiktok"}
DEADLINE_SECONDS = 75  # one search, polling included
MAX_COMMENTS = 15
SITE_OPERATOR = re.compile(r"\bsite:(\S+)", re.IGNORECASE)


class LimecrawlSearch(BaseRetriever):
    """Finds the Limecrawl tools that fit the question, calls them at the same time and returns their text."""

    requires_scraping = False

    def __init__(self, query: str, query_domains: list[str] | None = None, **_: Any) -> None:
        self.domains = [*(query_domains or []), *SITE_OPERATOR.findall(query)]
        self.query = SITE_OPERATOR.sub("", query).strip()
        self.api_key = os.environ.get("LIMECRAWL_API_KEY", "")
        self.base_url = os.environ.get("LIMECRAWL_BASE_URL", "https://api.limecrawl.com").rstrip("/")
        self.read_per_platform = _number("LIMECRAWL_READ", 1, 0, 5)
        self.max_credits = _number("LIMECRAWL_MAX_CREDITS", 6, 1, 100)
        self._deadline = 0.0

    def search(self, max_results: int = 7) -> list[dict[str, str]]:
        """Up to `max_results` from each tool."""
        if not self.api_key:
            logger.warning("LIMECRAWL_API_KEY is not set; the limecrawl retriever returns no results.")
            return []
        if max_results <= 0 or not self.query:
            return []
        jobs = self._jobs(max_results)
        if not jobs:
            return []
        self._deadline = time.monotonic() + DEADLINE_SECONDS
        with ThreadPoolExecutor(len(jobs)) as pool:
            found = list(pool.map(lambda job: self._safely(*job)[:max_results], jobs))
        # One result from each tool in turn, so a caller that keeps only the first few still covers all of them.
        mixed: dict[str, dict[str, str]] = {}
        for item in chain.from_iterable(zip_longest(*found)):
            if item:
                mixed.setdefault(item["href"], item)
        return list(mixed.values())

    def _jobs(self, limit: int) -> list[tuple[str, Callable[[], list[dict[str, str]]]]]:
        fixed = os.environ.get("LIMECRAWL_PLATFORMS")
        calls = [] if fixed else self._chosen()
        if not calls:
            names = [n for n in _platforms(self.domains, fixed or DEFAULT_PLATFORMS) if n in READERS.values()]
            return [(name, lambda name=name: self._reader(name, self.query)) for name in names]
        jobs, left = [], self.max_credits
        for call in calls:
            reader = READERS.get(call.tool.path)
            cost = call.tool.credits + (self.read_per_platform if reader in READS_MORE else 0) + ("location" in call.inputs)
            if cost > left:
                continue
            left -= cost
            if reader:
                jobs.append((call.tool.path, lambda reader=reader, call=call: self._reader(reader, call.inputs["query"])))
            else:
                jobs.append((call.tool.path, lambda call=call: self._any(call, limit)))
        logger.info("Limecrawl tools: %s", ", ".join(name for name, _ in jobs))
        return jobs

    def _chosen(self) -> list[tools.Call]:
        """The LLM's choice, or nothing: the search then uses the default platforms."""
        try:
            listed = tools.available()
            if self.domains:
                wanted = _platforms(self.domains, ",".join(DOMAINS))
                listed = {path: tool for path, tool in listed.items() if tool.platform in wanted}
            return tools.choose(self.query, listed, date.today().isoformat()) if listed else []
        except Exception as error:  # noqa: BLE001 - LLM clients fail in their own ways, and the search must go on
            logger.warning("Limecrawl could not choose tools (%s); using %s.", _reason(error), DEFAULT_PLATFORMS)
            return []

    def _safely(self, name: str, job: Callable[[], list[dict[str, str]]]) -> list[dict[str, str]]:
        try:
            return job()
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as error:
            logger.warning("Limecrawl %s search failed: %s", name, _reason(error))
            return []

    def _reader(self, name: str, query: str) -> list[dict[str, str]]:
        return getattr(self, f"_{name}")(query)

    def _any(self, call: tools.Call, limit: int) -> list[dict[str, str]]:
        """Any tool without a reader of its own."""
        inputs: dict[str, Any] = dict(call.inputs)
        if place := inputs.pop("location", None):
            spot = (self._get("/v1/facebook/marketplace/location/search", query=place).get("locations") or [])[0:1]
            if not spot:
                return []
            inputs |= {"lat": spot[0]["latitude"], "lng": spot[0]["longitude"]}
        return rows.rows(self._get(call.tool.path, **inputs), call.tool.path, limit)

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

    def _reddit(self, query: str) -> list[dict[str, str]]:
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

        posts = self._get("/v1/reddit/search", query=query, trim="true").get("posts") or []
        return self._read([p for p in posts if not p.get("over_18")][:10], one)

    def _youtube(self, query: str) -> list[dict[str, str]]:
        def one(video: dict[str, Any], read: bool) -> dict[str, str] | None:
            spoken = self._detail("/v1/youtube/videos/transcript", video["url"]) if read else {}
            text = spoken.get("transcript_only_text")
            # A search row is only a title, so a video without its transcript is no evidence.
            return _result(video["url"], video.get("title"), _views(video.get("viewCountInt")), [text]) if text else None

        videos = self._get("/v1/youtube/search", query=query).get("videos") or []
        # Not every video has a transcript, so look a little further than needed.
        found: list[dict[str, str]] = []
        for video in videos[: self.read_per_platform + 2]:
            if len(found) < self.read_per_platform:
                found += self._read([video], one)
        return found

    def _tiktok(self, query: str) -> list[dict[str, str]]:
        def one(video: dict[str, Any], read: bool) -> dict[str, str] | None:
            url = f"https://www.tiktok.com/@{video['author']['uniqueId']}/video/{video['id']}"
            spoken = self._detail("/v1/tiktok/videos/transcript", url).get("transcript") if read else None
            views = (video.get("stats") or {}).get("playCount")
            return _result(url, video.get("desc"), _views(views), [f"Transcript: {spoken}" if spoken else ""])

        found = self._get("/v1/tiktok/search/keyword", query=query).get("search_item_list") or []
        return self._read([v for v in found if not v.get("isAd")][:10], one)

    def _threads(self, query: str) -> list[dict[str, str]]:
        def one(post: dict[str, Any], _read: bool) -> dict[str, str] | None:
            text = (post.get("caption") or {}).get("text")
            facts = f"Threads, @{post['user']['username']}, {post.get('like_count') or 0} likes"
            return _result(post["url"], None, facts, [text]) if text else None

        return self._read((self._get("/v1/threads/search", query=query).get("posts") or [])[:10], one)

    def _bluesky(self, query: str) -> list[dict[str, str]]:
        def one(post: dict[str, Any], _read: bool) -> dict[str, str] | None:
            record, handle = post["record"], post["author"]["handle"]
            url = f"https://bsky.app/profile/{handle}/post/{post['uri'].rsplit('/', 1)[-1]}"
            facts = f"Bluesky, @{handle}, {(record.get('createdAt') or '')[:10]}, {post.get('likeCount') or 0} likes"
            return _result(url, None, facts, [record["text"]]) if record.get("text") else None

        return self._read((self._get("/v1/bluesky/search", query=query, sort="top").get("posts") or [])[:10], one)


def _platforms(domains: list[str], names: str) -> list[str]:
    chosen = [p.strip().lower() for p in names.split(",")]
    known = list(dict.fromkeys(p for p in chosen if p in DOMAINS))
    if not domains:
        return known
    hosts = [re.sub(r"^(https?://)?(www\.)?", "", d.strip(" ,").lower()).split("/")[0] for d in domains]
    return [p for p in known if any(h == d or h.endswith(f".{d}") for h in hosts for d in DOMAINS[p])]


def _number(name: str, default: int, low: int, high: int) -> int:
    try:
        return min(max(int(os.environ.get(name, default)), low), high)
    except ValueError:
        return default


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
