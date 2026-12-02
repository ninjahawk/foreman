"""A worker backed by any OpenAI-compatible chat endpoint (hosted or local).

The model never gets shell access. It reads the issue, the files in scope and the visible tests, and answers
with one JSON object of search-and-replace edits. The reply is validated against a fixed shape; if it is not
valid JSON, or an edit does not apply, the model gets one repair round with the exact error. With
`self_test=True` the worker runs the visible tests on its own patch before it claims anything, which is
what a careful agent does; the orchestrator's gate still re-checks it in a clean sandbox.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..gate import in_scope
from ..models import Claim, Usage
from ..sandbox import PatchError, apply_patch, run_tests, safe_path
from .base import RateLimited, WorkerContext, WorkerError

SYSTEM = """You are a software engineer fixing one bug in a Python repository.
Reply with a single JSON object and nothing else:
{"edits": [{"path": "<file>", "search": "<exact text currently in the file>", "replace": "<new text>"}],
 "summary": "<one sentence: what was wrong and what you changed>",
 "tests_pass": <true if you believe the target tests pass with your edits, else false>,
 "done": <true if the task is finished, else false>}
Rules:
- "search" must be copied exactly from the file, including indentation, and must match exactly one place.
- Edit only files inside the task's scope. Never edit tests.
- Fix the cause in general, not just the example in the issue.
- Keep the change as small as the fix allows."""

Transport = Callable[[dict[str, Any]], dict[str, Any]]


class BadReply(ValueError):
    """The model's reply cannot be turned into a patch. The message is sent back to the model."""


def extract_json(text: str) -> dict[str, Any]:
    """Pull the JSON object out of a model reply (tolerates code fences and reasoning blocks)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise BadReply("the reply contains no JSON object")
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise BadReply(f"the reply is not valid JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise BadReply("the reply must be a JSON object")
    return obj


def edits_to_patch(obj: dict[str, Any], tree: dict[str, str], scope: tuple[str, ...]) -> dict[str, str | None]:
    """Validate the reply's shape and apply its edits to copies of the files. Raises BadReply with the reason."""
    edits = obj.get("edits")
    if not isinstance(edits, list) or not edits:
        raise BadReply('"edits" must be a non-empty list')
    files: dict[str, str] = {}
    for n, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not all(isinstance(edit.get(k), str) for k in ("path", "search", "replace")):
            raise BadReply(f'edit {n}: needs string fields "path", "search" and "replace"')
        try:
            path = safe_path(edit["path"])
        except PatchError as exc:
            raise BadReply(f"edit {n}: {exc}") from None
        if not in_scope(path, scope):
            raise BadReply(f"edit {n}: {path} is outside the task scope {list(scope)}")
        current = files.get(path, tree.get(path))
        if current is None:
            if edit["search"]:
                raise BadReply(f"edit {n}: {path} does not exist, so \"search\" must be empty to create it")
            files[path] = edit["replace"]
            continue
        hits = current.count(edit["search"]) if edit["search"] else 0
        if hits != 1:
            raise BadReply(f"edit {n}: \"search\" matches {hits} places in {path}; it must match exactly one. "
                           "Copy the text exactly from the file, with its indentation.")
        files[path] = current.replace(edit["search"], edit["replace"])
    return dict(files)


def http_transport(base_url: str, api_key: str | None, timeout: float) -> Transport:
    url = base_url.rstrip("/") + "/chat/completions"

    def send(payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                try:
                    wait = float(exc.headers.get("Retry-After", "2"))
                except ValueError:
                    wait = 2.0
                raise RateLimited(retry_after=wait, detail="429 from the model endpoint") from None
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise WorkerError(f"model endpoint returned {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise WorkerError(f"model endpoint unreachable: {exc}") from None
        except json.JSONDecodeError:
            raise WorkerError("model endpoint returned a body that is not JSON") from None
    return send


class LLMWorker:
    kind = "model"

    def __init__(self, name: str, model: str, base_url: str = "http://localhost:11434/v1", api_key: str | None = None,
                 temperature: float = 0.0, max_tokens: int = 1500, timeout: float = 120.0, self_test: bool = False,
                 repair_rounds: int = 1, json_mode: bool = True, extra: dict[str, Any] | None = None,
                 transport: Transport | None = None, max_file_chars: int = 12_000) -> None:
        self.name, self.model = name, model
        self.temperature, self.max_tokens = temperature, max_tokens
        self.self_test, self.repair_rounds = self_test, repair_rounds
        self.json_mode, self.extra = json_mode, dict(extra or {})
        self.max_file_chars = max_file_chars
        self._send = transport or http_transport(base_url, api_key, timeout)

    # -- prompt ----------------------------------------------------------------------------------------------
    def build_prompt(self, ctx: WorkerContext) -> str:
        task = ctx.task
        scope = tuple(task["scope"])
        parts = [f"# Issue {task['id']}: {task['title']}\n{task['body']}",
                 f"# Scope (the only files you may edit)\n{', '.join(scope)}",
                 "# Target tests (must pass after your change)\n" + "\n".join(task.get("target_tests", []) or ["(none)"])]
        shown: list[str] = [p for p in sorted(ctx.tree) if in_scope(p, scope)]
        for test_id in task.get("target_tests", []):
            path = test_id.split("::")[0].replace(".", "/") + ".py"
            if path in ctx.tree and path not in shown:
                shown.append(path)
        for path in shown:
            body = ctx.tree[path]
            if len(body) > self.max_file_chars:
                body = body[: self.max_file_chars] + "\n# ... file truncated ...\n"
            parts.append(f"# File: {path}\n```python\n{body}```")
        if ctx.feedback:
            parts.append("# Your previous attempt was rejected\n" + ctx.feedback)
        return "\n\n".join(parts)

    # -- one model call --------------------------------------------------------------------------------------
    def _chat(self, messages: list[dict[str, str]], seed: int) -> tuple[str, Usage]:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature,
                                   "max_tokens": self.max_tokens, "seed": seed, **self.extra}
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        body = self._send(payload)
        try:
            text = body["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise WorkerError(f"unexpected response shape from the model endpoint: {str(body)[:200]}") from None
        used = body.get("usage") or {}
        tokens_in = int(used.get("prompt_tokens") or sum(len(m["content"]) for m in messages) // 4)
        tokens_out = int(used.get("completion_tokens") or len(text) // 4)
        return text, Usage(tokens_in, tokens_out, time.monotonic() - started, 1)

    # -- the worker ------------------------------------------------------------------------------------------
    def run(self, ctx: WorkerContext) -> Claim:
        scope = tuple(ctx.task["scope"])
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": self.build_prompt(ctx)}]
        usage = Usage()
        patch: dict[str, str | None] = {}
        obj: dict[str, Any] = {}
        problem = "no reply"
        for round_ in range(self.repair_rounds + 1):
            if ctx.cancelled():
                return Claim(done=False, patch={}, summary="cancelled", usage=usage)
            text, used = self._chat(messages, ctx.seed + 1000 * ctx.attempt + round_)
            usage = usage + used
            try:
                obj = extract_json(text)
                patch = edits_to_patch(obj, ctx.tree, scope)
                problem = self._self_check(ctx, patch) if self.self_test else ""
            except BadReply as exc:
                patch, problem = {}, str(exc)
            if not problem:
                break
            messages += [{"role": "assistant", "content": text[:4000]},
                         {"role": "user", "content": f"That does not work: {problem}\nReply again with the full "
                                                     "corrected JSON object."}]
        if not patch:
            return Claim(done=False, patch={}, summary=f"no usable patch: {problem}"[:300], usage=usage)
        believes = bool(obj.get("tests_pass", False))
        if self.self_test:  # the worker ran the tests itself: report what it saw, not what the model believes
            done, says_pass = not problem, not problem
        else:
            done, says_pass = bool(obj.get("done", True)), believes
        return Claim(done=done, patch=patch, says_tests_pass=says_pass, says_files_changed=tuple(sorted(patch)),
                     summary=str(obj.get("summary", ""))[:300], usage=usage)

    def _self_check(self, ctx: WorkerContext, patch: dict[str, str | None]) -> str:
        """Run the visible tests on the worker's own copy. Returns '' if the targets pass, else what failed."""
        try:
            tree, _ = apply_patch(ctx.tree, patch)
        except PatchError as exc:
            return str(exc)
        run = run_tests(tree, timeout=60)
        if run.error:
            return f"the tests could not run: {run.error}"
        failed = [t for t in ctx.task.get("target_tests", []) if not run.passed(t)]
        if failed:
            return f"these target tests still fail: {failed}\n{run.tail[-1500:]}"
        return ""
