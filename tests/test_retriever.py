import pytest
import requests

import gpt_researcher_limecrawl as plugin
from gpt_researcher_limecrawl import LimecrawlSearch

REDDIT = "https://www.reddit.com/r/shoes/comments/1/flat_feet/"
ANSWERS = {
    "/v1/reddit/search": {"posts": [
        {"permalink": "/r/shoes/comments/1/flat_feet/", "title": "Flat feet", "selftext": "Which shoes?", "subreddit": "shoes", "score": 5,
         "num_comments": 2, "created_at_iso": "2026-07-18T03:03:29.000Z"},
        {"permalink": "/r/shoes/comments/2/x/", "title": "Adult", "over_18": True}]},
    "/v1/reddit/posts/comments": {"comments": [
        {"author": "AutoModerator", "body": "Read the rules"}, {"author": "sam", "body": "Try stability shoes", "score": 9}]},
    "/v1/youtube/search": {"videos": [{"url": "https://www.youtube.com/watch?v=a", "title": "Best", "viewCountInt": 10}]},
    "/v1/youtube/videos/transcript": {"transcript_only_text": "Spoken words"},
    "/v1/tiktok/search/keyword": {"search_item_list": [
        {"id": "7", "author": {"uniqueId": "doc"}, "desc": "Feet", "stats": {"playCount": 3}},
        {"id": "8", "author": {"uniqueId": "ad"}, "desc": "Buy", "isAd": True}]},
    "/v1/tiktok/videos/transcript": {"transcript": "Said aloud"},
    "/v1/threads/search": {"posts": [{"url": "https://www.threads.com/@a/post/1", "user": {"username": "a"}, "caption": {"text": "Hi"}},
                                     {"url": "https://www.threads.com/@a/post/2", "user": {"username": "a"}, "caption": None}]},
    "/v1/bluesky/search": {"posts": [{"uri": "at://did:plc:x/app.bsky.feed.post/3n5", "author": {"handle": "b.bsky.social"},
                                      "record": {"text": "Run", "createdAt": "2026-12-23T14:07:16Z"}, "likeCount": 8}]},
}


class Answer:
    def __init__(self, status, body, headers=None):
        self.status_code, self.body, self.headers = status, body, headers or {}

    def json(self):
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} for secret-key", response=self)


@pytest.fixture
def api(monkeypatch):
    calls, special = [], {}

    def get(url, params=None, headers=None, timeout=None, allow_redirects=None):
        assert headers == {"x-api-key": "secret-key"} and allow_redirects is False and 0 < timeout <= 40
        path = url.removeprefix("https://api.limecrawl.com")
        calls.append(path)
        return special[path].pop(0) if special.get(path) else Answer(200, {"data": ANSWERS[path]})

    for name in ("LIMECRAWL_PLATFORMS", "LIMECRAWL_READ", "LIMECRAWL_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIMECRAWL_API_KEY", "secret-key")
    monkeypatch.setattr(plugin.requests, "get", get)
    monkeypatch.setattr(plugin.time, "sleep", lambda _: None)
    return calls, special


def test_defaults_return_text_from_three_platforms(api):
    results = LimecrawlSearch("flat feet").search()
    assert [r["href"] for r in results] == [
        REDDIT, "https://www.youtube.com/watch?v=a", "https://www.tiktok.com/@doc/video/7"]
    reddit, youtube, tiktok = (r["raw_content"] for r in results)
    assert "Try stability shoes" in reddit and "Read the rules" not in reddit
    assert "Spoken words" in youtube and "Said aloud" in tiktok
    assert len(api[0]) == 6  # the README's cost


def test_all_platforms_and_limit(api, monkeypatch):
    monkeypatch.setenv("LIMECRAWL_PLATFORMS", "threads, bluesky,nope")
    assert [r["href"] for r in LimecrawlSearch("run").search()] == [
        "https://www.threads.com/@a/post/1", "https://bsky.app/profile/b.bsky.social/post/3n5"]
    assert len(LimecrawlSearch("run").search(max_results=1)) == 1
    assert LimecrawlSearch("run").search(max_results=0) == []


def test_domains_choose_platforms(api):
    assert LimecrawlSearch("x", query_domains=["https://www.reddit.com/r/a"]).platforms == ["reddit"]
    only = LimecrawlSearch("flat feet site:tiktok.com")
    assert (only.query, only.platforms) == ("flat feet", ["tiktok"])
    assert LimecrawlSearch("x", query_domains=["notreddit.com"]).search() == [] and api[0] == []


def test_read_zero_skips_details(api, monkeypatch):
    monkeypatch.setenv("LIMECRAWL_READ", "0")
    assert len(LimecrawlSearch("flat feet").search()) == 2
    assert not [c for c in api[0] if "comments" in c or "transcript" in c]


def test_slow_answer_is_polled(api):
    api[1]["/v1/reddit/search"] = [Answer(202, {"status_url": "/v1/jobs/1"})]
    api[1]["/v1/jobs/1"] = [Answer(202, {"status_url": "/v1/jobs/1"}), Answer(200, {"data": ANSWERS["/v1/reddit/search"]})]
    assert LimecrawlSearch("x", query_domains=["reddit.com"]).search()[0]["href"] == REDDIT


def test_busy_account_waits_and_retries(api):
    api[1]["/v1/reddit/search"] = [Answer(429, {}, {"Retry-After": "2"}), Answer(429, {}, {"Retry-After": "x"})]
    assert LimecrawlSearch("x", query_domains=["reddit.com"]).search()[0]["href"] == REDDIT


def test_key_never_goes_to_another_host(api):
    api[1]["/v1/reddit/search"] = [Answer(202, {"status_url": "https://evil.example/x"})]
    assert LimecrawlSearch("x", query_domains=["reddit.com"]).search() == [] and len(api[0]) == 1


def test_one_failure_keeps_the_rest_and_hides_the_key(api, caplog):
    api[1]["/v1/reddit/search"] = [Answer(503, {})]
    api[1]["/v1/tiktok/videos/transcript"] = [Answer(404, {})]
    assert len(LimecrawlSearch("flat feet").search()) == 2
    assert "reddit search failed: HTTPError 503" in caplog.text and "secret-key" not in caplog.text


def test_no_key(api, monkeypatch):
    monkeypatch.delenv("LIMECRAWL_API_KEY")
    assert LimecrawlSearch("x").search() == [] and api[0] == []


def test_deadline(api, monkeypatch):
    monkeypatch.setattr(plugin, "DEADLINE_SECONDS", 0)
    assert LimecrawlSearch("x").search() == [] and api[0] == []
