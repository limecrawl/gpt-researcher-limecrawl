# gpt-researcher-limecrawl

A [GPT Researcher](https://github.com/assafelovic/gpt-researcher) retriever for public data: posts, comments, video transcripts, profiles, ads, shop products, marketplace listings, news and web results. It uses the [Limecrawl](https://limecrawl.com) API and is maintained by Limecrawl.

For each search, the LLM you already use in GPT Researcher picks up to 3 of about 130 Limecrawl tools:

| Question | Tools it can pick |
|---|---|
| What ads is Nike running? | Meta Ad Library, TikTok ads |
| Best-selling lip gloss | TikTok Shop search |
| Is the Dyson Airwrap worth it? | Reddit and its comments, YouTube and TikTok transcripts |
| Used Corolla prices in Chicago | Facebook Marketplace |
| Latest news on the EU AI Act | News and web search |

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
| `LIMECRAWL_PLATFORMS` | not set | Set it to skip the choice and always search these: any of `reddit`, `youtube`, `tiktok`, `threads`, `bluesky` |
| `LIMECRAWL_MAX_CREDITS` | `6` | The most credits one search may use |
| `LIMECRAWL_READ` | `1` | Results of a Reddit, YouTube or TikTok search read in depth (comments or transcript), 0 to 5 |

## How it works

- The tool list comes from [limecrawl.com/llms.txt](https://limecrawl.com/llms.txt), so new tools appear without an update.
- The choice is one short request (about 4,000 tokens) to your `FAST_LLM`. With a local model, give it a context of at least 8,000 tokens.
- Every choice is checked: only real tools, only inputs they take, and never a link that your question does not contain.
- If the LLM gives no usable choice, it searches Reddit, YouTube and TikTok.
- Results carry their text under `raw_content` (`requires_scraping = False`) with a link to the source, up to `max_results` per tool.
- `query_domains` and `site:` limit the tools to those sites, e.g. `reddit.com`. Domains outside the platforms Limecrawl covers return nothing.
- A tool that fails is skipped and logged. It never stops the report.

## Cost

Most calls cost one credit; reading comments or a transcript costs one more. One search uses up to 6 credits (`LIMECRAWL_MAX_CREDITS`), and GPT Researcher makes several searches per report. Failed calls are not charged.

### Free credits

New accounts start with 100 free credits. For 1,000 more, enter the code `GPTR1000` on the [Billing page](https://limecrawl.com/billing). It works once per person, for the first 50 people, until 26 March 2027. The credits last 90 days.

## Limits

- Public data only. Posts are opinions: check important claims against other sources.
- The LLM can pick a tool that fits poorly. Set `LIMECRAWL_PLATFORMS` when you want the same sources every time.

## Development

```bash
uv run --no-project --with pytest --with requests pytest
```
