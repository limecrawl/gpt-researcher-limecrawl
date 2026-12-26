"""Limecrawl's public tool list, and the choice of tools for one question by the user's own LLM."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import requests

logger = logging.getLogger(__name__)

LIST_URL = "https://limecrawl.com/llms.txt"  # generated from the live API, so a new tool needs no new version here
LLM_SECONDS = 25
MAX_CALLS = 3
# What a question can hold. Anything else (ids, cursors, filters) would be a guess.
INPUTS = {"query", "location", "url", "handle", "username", "hashtag", "subreddit", "companyName", "advertiser_name"}
LINE = re.compile(r"^- \[(?P<name>[^\]]+)\]\([^)]*\): `GET (?P<path>/v1/[\w/-]+)`(?P<inputs>.*?) — "
                  r"(?P<credits>\d+) credits? per request\. (?P<about>.*)$")
INPUT = re.compile(r"`(\w+)`( \(required\))?")
URL = re.compile(r"https?://[^\s\"'<>)]+")

PROMPT = """You choose data tools for a research question. Today is {today}.

Tools, one per line: path (inputs) what it returns
{tools}

Question: {question}

Pick 1 to {limit} tools whose data answers the question best, the best first.
- Match the subject: ads need an ad tool, products a shop tool, opinions Reddit or video search, a named account its profile or posts.
- Prefer different sources. Do not pick a tool that only fits loosely.
- `query` is a short search phrase of 2 to 5 words, never the whole question.
- `location` is a city and its country, like "Chicago, United States". Pick a large city when the question gives none.
- Use an account name or link only when the question gives it or it is a well-known brand's own name.
Answer with JSON only: [{{"path": "/v1/...", "inputs": {{"query": "..."}}}}]"""


@dataclass(frozen=True)
class Tool:
    path: str
    required: frozenset[str]
    inputs: frozenset[str]
    credits: int
    about: str

    @property
    def platform(self) -> str:
        return self.path.split("/")[2]


@dataclass(frozen=True)
class Call:
    tool: Tool
    inputs: dict[str, str]


def parse(text: str) -> dict[str, Tool]:
    tools = {}
    for line in text.splitlines():
        if not (found := LINE.match(line)):
            continue
        named = INPUT.findall(found["inputs"])
        required = frozenset(name for name, needed in named if needed)
        inputs = frozenset(name for name, _ in named) & INPUTS
        if {"query", "lat", "lng"} <= {name for name, _ in named}:  # Marketplace: a search around a place
            required, inputs = frozenset({"query", "location"}), frozenset({"query", "location"})
        if required <= INPUTS and (inputs or not named):
            about = re.split(r"(?<=[.;]) ", found["about"])[0][:140]
            tools[found["path"]] = Tool(found["path"], required, inputs, int(found["credits"]), f"{found['name']}. {about}")
    return tools


@lru_cache(maxsize=1)
def available() -> dict[str, Tool]:
    response = requests.get(LIST_URL, timeout=15)
    response.raise_for_status()
    if not (tools := parse(response.text)):
        raise ValueError("the tool list could not be read")
    return tools


def choose(question: str, tools: dict[str, Tool], today: str) -> list[Call]:
    """The calls for one question, at most `MAX_CALLS`. Empty when the LLM gives no usable answer."""
    if not URL.search(question):  # a link the question does not give would be invented
        tools = {path: tool for path, tool in tools.items() if "url" not in tool.required}
    listed = "\n".join(f"{t.path} ({', '.join(sorted(t.inputs))}) {t.about}" for t in tools.values())
    answer = _ask(PROMPT.format(today=today, tools=listed, question=question, limit=MAX_CALLS))
    return checked(answer, question, tools)


def checked(answer: str, question: str, tools: dict[str, Tool]) -> list[Call]:
    """Only real tools, with inputs they take. An LLM's answer is a suggestion, not a command."""
    found = re.search(r"\[.*\]", answer or "", re.DOTALL)
    try:
        picks = json.loads(found[0]) if found else []
    except ValueError:
        return []
    links = [link.rstrip(".,;?!") for link in URL.findall(question)]
    calls: list[Call] = []
    for pick in picks:
        if not isinstance(pick, dict) or not (tool := tools.get(str(pick.get("path")))):
            continue
        given = pick.get("inputs") if isinstance(pick.get("inputs"), dict) else {}
        inputs = {k: str(v).strip()[:200] for k, v in given.items() if k in tool.inputs and isinstance(v, str | int) and str(v).strip()}
        if "url" in inputs and inputs["url"] not in links:
            del inputs["url"]
        for name in ("handle", "username", "hashtag", "subreddit"):
            if name in inputs:
                inputs[name] = re.sub(r"^(@|#|/?r/)", "", inputs[name])
        call = Call(tool, inputs)
        if tool.required <= inputs.keys() and (inputs or not tool.inputs) and call not in calls:
            calls.append(call)
    return calls[:MAX_CALLS]


def _ask(prompt: str) -> str:
    """One answer from the LLM that GPT Researcher is set up with (`FAST_LLM`)."""
    from gpt_researcher.config import Config
    from gpt_researcher.utils.llm import create_chat_completion

    async def ask() -> Any:
        config = Config()
        return await asyncio.wait_for(
            create_chat_completion(
                messages=[{"role": "user", "content": prompt}],
                model=config.fast_llm_model,
                llm_provider=config.fast_llm_provider,
                llm_kwargs=config.llm_kwargs,
                temperature=0,
                max_tokens=2000,
            ),
            LLM_SECONDS,
        )

    # GPT Researcher calls `search` inside its own event loop, so the request needs a thread with another one.
    with ThreadPoolExecutor(1) as pool:
        return str(pool.submit(asyncio.run, ask()).result())
