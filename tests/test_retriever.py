import pytest
import requests

import gpt_researcher_limecrawl as plugin
from gpt_researcher_limecrawl import LimecrawlSearch, rows, tools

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

LISTED = """# Limecrawl
- [Reddit Search](https://x/a): `GET /v1/reddit/search` — `query` (required), `sort`, `cursor` — 1 credit per request. Posts. More.
- [TikTok Shop search](https://x/b): `GET /v1/tiktok/shop/search` — `query` (required), `page` — 1 credit per request. Products.
- [TikTok Audience](https://x/c): `GET /v1/tiktok/audience` — `handle` (required) — 4 credits per request. Where followers are.
- [TikTok Comments](https://x/d): `GET /v1/tiktok/videos/comments` — `url` (required), `cursor` — 1 credit per request. Comments.
- [Facebook Marketplace search](https://x/e): `GET /v1/facebook/marketplace/search` — `query`, `lat`, `lng` — 1 credit per request. Items.
- [TikTok Live room](https://x/f): `GET /v1/tiktok/live` — `room_id` (required) — 1 credit per request. A room.
- [Requests Request status](https://x/g): `GET /v1/jobs/{job_id}`. The result of a request.
"""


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

    for name in ("LIMECRAWL_PLATFORMS", "LIMECRAWL_READ", "LIMECRAWL_BASE_URL", "LIMECRAWL_MAX_CREDITS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIMECRAWL_API_KEY", "secret-key")
    monkeypatch.setattr(tools, "available", lambda: tools.parse(LISTED))
    monkeypatch.setattr(tools, "_ask", lambda prompt: "no idea")  # so the default platforms are used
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
    assert len(LimecrawlSearch("run").search(max_results=1)) == 2  # one from each
    assert LimecrawlSearch("run").search(max_results=0) == []


def test_domains_choose_platforms(api):
    def used(*domains, query="x"):
        return [name for name, _ in LimecrawlSearch(query, query_domains=list(domains))._jobs(5)]

    assert used("https://www.reddit.com/r/a") == ["reddit"]
    assert used(query="x site:youtube.com") == ["youtube"]
    assert used("example.com") == [] == used("notreddit.com")
    assert LimecrawlSearch("shoes site:youtube.com").query == "shoes"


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


def choice(monkeypatch, answer):
    monkeypatch.setattr(tools, "_ask", lambda prompt: answer)


def test_tool_list_keeps_what_a_question_can_fill():
    listed = tools.parse(LISTED)
    assert sorted(listed) == ["/v1/facebook/marketplace/search", "/v1/reddit/search", "/v1/tiktok/audience",
                              "/v1/tiktok/shop/search", "/v1/tiktok/videos/comments"]
    assert listed["/v1/tiktok/audience"].credits == 4 and listed["/v1/reddit/search"].inputs == {"query"}


def test_llm_choice_is_checked():
    listed = tools.parse(LISTED)
    answer = """Sure! [{"path": "/v1/tiktok/shop/search", "inputs": {"query": "lip gloss", "page": "9"}},
      {"path": "/v1/made/up", "inputs": {"query": "x"}}, {"path": "/v1/tiktok/audience", "inputs": {"handle": "@nike"}},
      {"path": "/v1/tiktok/videos/comments", "inputs": {"url": "https://invented.example"}}, "junk"]"""
    calls = tools.checked(answer, "best lip gloss", listed)
    assert [(c.tool.path, c.inputs) for c in calls] == [
        ("/v1/tiktok/shop/search", {"query": "lip gloss"}), ("/v1/tiktok/audience", {"handle": "nike"})]
    assert tools.checked("[{broken", "q", listed) == [] == tools.checked("", "q", listed)


def test_link_tools_only_when_the_question_has_the_link(monkeypatch):
    seen = []
    monkeypatch.setattr(tools, "_ask", lambda prompt: seen.append(prompt) or
                        '[{"path": "/v1/tiktok/videos/comments", "inputs": {"url": "https://www.tiktok.com/@a/video/1"}}]')
    listed = tools.parse(LISTED)
    assert tools.choose("what do people say", listed, "2026-01-01") == []
    assert len(tools.choose("comments on https://www.tiktok.com/@a/video/1?", listed, "2026-01-01")) == 1
    assert "videos/comments" not in seen[0] and "videos/comments" in seen[1]


def test_chosen_tools_are_called(api, monkeypatch):
    choice(monkeypatch, """[{"path": "/v1/tiktok/shop/search", "inputs": {"query": "lip gloss"}},
                            {"path": "/v1/reddit/search", "inputs": {"query": "lip gloss"}}]""")
    api[1]["/v1/tiktok/shop/search"] = [Answer(200, {"data": {"products": [
        {"title": "Gloss", "sold_count": 7, "product_id": "1729481803227566104", "image": "https://x/y.jpg",
         "seo_url": {"canonical_url": "https://shop.tiktok.com/us/pdp/gloss/1"}}]}})]
    found = LimecrawlSearch("best lip gloss").search()
    assert found[0]["href"] == "https://shop.tiktok.com/us/pdp/gloss/1" and found[0]["raw_content"] == "title: Gloss\nsold_count: 7"
    assert found[1]["href"] == REDDIT and not [c for c in api[0] if "youtube" in c]


def test_credit_limit(api, monkeypatch):
    monkeypatch.setenv("LIMECRAWL_MAX_CREDITS", "3")
    choice(monkeypatch, """[{"path": "/v1/tiktok/audience", "inputs": {"handle": "nike"}},
                            {"path": "/v1/reddit/search", "inputs": {"query": "nike"}}]""")
    LimecrawlSearch("who follows nike").search()
    assert api[0] == ["/v1/reddit/search", "/v1/reddit/posts/comments"]


def test_place_becomes_coordinates(api, monkeypatch):
    choice(monkeypatch, """[{"path": "/v1/facebook/marketplace/search", "inputs": {"query": "sofa", "location": "Paris, France"}}]""")
    api[1]["/v1/facebook/marketplace/location/search"] = [Answer(200, {"data": {"locations": [{"latitude": 48.8, "longitude": 2.3}]}})]
    api[1]["/v1/facebook/marketplace/search"] = [Answer(200, {"data": {"listings": [
        {"id": "5", "title": "Sofa", "url": "https://www.facebook.com/marketplace/item/5"}]}})]
    assert LimecrawlSearch("used sofas in Paris").search()[0]["title"] == "Sofa"


def test_llm_failure_uses_the_default_platforms(api, monkeypatch):
    def broken(prompt):
        raise RuntimeError("no model for secret-key")
    monkeypatch.setattr(tools, "_ask", broken)
    assert len(LimecrawlSearch("flat feet").search()) == 3


def test_fixed_platforms_never_ask_the_llm(api, monkeypatch):
    monkeypatch.setenv("LIMECRAWL_PLATFORMS", "bluesky")
    monkeypatch.setattr(tools, "_ask", lambda prompt: pytest.fail("asked"))
    assert len(LimecrawlSearch("run").search()) == 1


def test_rows_of_a_profile_and_of_one_page():
    profile = rows.rows({"data": {"user": {"username": "nike", "biography": "Just Do It.", "is_verified": True,
                                           "bio_links": [{"url": "http://a.b"}]}}}, "/v1/instagram/profiles", 5)
    assert profile[0]["href"] == "https://www.instagram.com/nike/" and "Just Do It." in profile[0]["raw_content"]
    same = rows.rows({"ads": [{"url": "https://x/1", "body": "One"}, {"url": "https://x/1", "body": "Two"}]}, "/v1/a/b", 5)
    assert len(same) == 1 and "Two" in same[0]["raw_content"]
