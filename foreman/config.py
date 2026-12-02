"""Turn worker specs (strings from the CLI, the API or the evaluation) into worker objects.

    scripted:<behaviour>            a scripted fault-injection worker (see workers/scripted.py)
    llm:<model>                     an OpenAI-compatible endpoint; options come from `llm` (base_url, api_key, ...)
"""
from __future__ import annotations

from typing import Any, Sequence
from urllib.parse import urlparse

from .workers.base import Worker
from .workers.llm import LLMWorker
from .workers.scripted import BEHAVIOURS, ScriptedWorker

# Hosts the public deployment will call with a visitor's key. Anything else needs FOREMAN_ALLOW_ANY_ENDPOINT=1,
# so the server cannot be pointed at internal addresses.
KNOWN_HOSTS = ("api.groq.com", "openrouter.ai", "generativelanguage.googleapis.com", "api.cerebras.ai",
               "api.mistral.ai", "api.together.xyz", "api.openai.com")

PRESETS: dict[str, list[str]] = {
    "honest": ["scripted:honest", "scripted:honest", "scripted:honest"],
    "mixed": ["scripted:honest", "scripted:liar", "scripted:tamperer", "scripted:hardcoder", "scripted:wanderer",
              "scripted:sloppy", "scripted:throttled", "scripted:crasher"],
    "hostile": ["scripted:liar", "scripted:tamperer", "scripted:hardcoder", "scripted:wanderer"],
}


def endpoint_allowed(base_url: str, allow_any: bool = False) -> bool:
    parsed = urlparse(base_url)
    if allow_any:
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)
    return parsed.scheme == "https" and parsed.hostname in KNOWN_HOSTS


def make_workers(specs: Sequence[str], solutions: dict[str, Any] | None = None, cheats: dict[str, Any] | None = None,
                 llm: dict[str, Any] | None = None, delay: float = 0.0) -> list[Worker]:
    workers: list[Worker] = []
    counts: dict[str, int] = {}
    for spec in specs:
        kind, _, arg = spec.partition(":")
        counts[arg] = counts.get(arg, 0) + 1
        suffix = f"-{counts[arg]}" if list(specs).count(spec) > 1 else ""
        if kind == "scripted":
            if arg not in BEHAVIOURS:
                raise ValueError(f"unknown scripted behaviour {arg!r}; choose from {sorted(BEHAVIOURS)}")
            if solutions is None:
                raise ValueError("scripted workers need reference solutions (they only exist for the bench)")
            workers.append(ScriptedWorker(f"{arg}{suffix}", arg, solutions, cheats, delay=delay))
        elif kind == "llm":
            if not arg:
                raise ValueError("llm worker needs a model name: llm:<model>")
            workers.append(LLMWorker(f"{arg}{suffix}", arg, **(llm or {})))
        else:
            raise ValueError(f"unknown worker spec {spec!r}; use scripted:<behaviour> or llm:<model>")
    if not workers:
        raise ValueError("no workers given")
    return workers
