# gpt-researcher-limecrawl

A [GPT Researcher](https://github.com/assafelovic/gpt-researcher) retriever that reads what people say on social platforms: Reddit posts and comments, YouTube and TikTok transcripts, Threads and Bluesky posts. It uses the [Limecrawl](https://limecrawl.com) API and is maintained by Limecrawl.

## Install

```bash
pip install gpt-researcher-limecrawl
export RETRIEVER=limecrawl
export LIMECRAWL_API_KEY="your-limecrawl-key"
```

Create a key at [limecrawl.com](https://limecrawl.com). Combine it with a web retriever for a full report, e.g. `RETRIEVER=tavily,limecrawl`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `LIMECRAWL_PLATFORMS` | `reddit,youtube,tiktok` | Any of `reddit`, `youtube`, `tiktok`, `threads`, `bluesky` |
| `LIMECRAWL_READ` | `1` | Results per platform read in depth (comments or transcript), 0 to 5 |

## What it returns

- The text itself under `raw_content` (`requires_scraping = False`), with the link to the original post.
- One result from each platform in turn, so a small limit still covers all of them.
- YouTube videos only when their transcript could be read, because a title alone is no evidence. With `LIMECRAWL_READ=0` YouTube returns nothing.
- `query_domains` and `site:` select the platforms, e.g. `reddit.com` searches Reddit only. Other domains return nothing.
- A platform that fails is skipped and logged. It never stops the report.

## Cost

Each platform searched costs one credit, and each result read in depth costs one more. With the defaults, one search query uses up to 6 credits. GPT Researcher makes several queries per report. Failed calls are not charged.

### Free credits

New accounts start with 100 free credits. For 1,000 more, enter the code `GPTR1000` on the [Billing page](https://limecrawl.com/billing). It works once per person, for the first 50 people, until 26 March 2027. The credits last 90 days.

## Limits

- Public data only. Posts are opinions: check important claims against other sources.
- Popularity figures are as shown at the time of the search.

## Development

```bash
uv run --no-project --with pytest --with requests pytest
```
