"""GitHub: read issues and repository contents, open one pull request per accepted task.

Only the REST calls Foreman needs, on the standard library. The pull request body carries the evidence
receipt and the receipt chain head, so the head is published outside Foreman's own database.
"""
from __future__ import annotations

import base64
import io
import json
import tarfile
import urllib.error
import urllib.request
from typing import Any, Callable

from .sandbox import PatchError, Tree, safe_path
from .workers.base import RateLimited

API = "https://api.github.com"
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


class GitHubError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"GitHub {status}: {message}")
        self.status = status


def _urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class GitHub:
    def __init__(self, token: str | None = None, transport: Transport | None = None) -> None:
        self.token = token
        self._send = transport or _urllib_transport

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, raw: bool = False) -> Any:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "foreman",
                   "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        status, resp_headers, payload = self._send(method, API + path, headers, data)
        low = {k.lower(): v for k, v in resp_headers.items()}
        if status in (403, 429) and (low.get("x-ratelimit-remaining") == "0" or "retry-after" in low):
            raise RateLimited(retry_after=float(low.get("retry-after", "60")), detail="GitHub rate limit")
        if status >= 400:
            try:
                message = json.loads(payload).get("message", "")
            except (ValueError, AttributeError):
                message = payload[:200].decode("utf-8", "replace")
            raise GitHubError(status, message)
        return payload if raw else (json.loads(payload) if payload else {})

    # -- reading ---------------------------------------------------------------------------------------------
    def issues(self, repo: str, label: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Open issues, oldest first. Pull requests (which the API lists as issues) are left out."""
        query = f"?state=open&sort=created&direction=asc&per_page={min(limit, 100)}"
        if label:
            query += f"&labels={label}"
        items = self._call("GET", f"/repos/{repo}/issues{query}")
        return [i for i in items if "pull_request" not in i][:limit]

    def default_branch(self, repo: str) -> str:
        return self._call("GET", f"/repos/{repo}")["default_branch"]

    def tree(self, repo: str, ref: str) -> Tree:
        """Repository contents at `ref` as a Tree. The archive is read in memory; nothing is written to disk."""
        blob = self._call("GET", f"/repos/{repo}/tarball/{ref}", raw=True)
        out: Tree = {}
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member in tar:
                if not member.isfile() or member.size > 400_000:
                    continue
                _, _, rel = member.name.partition("/")  # drop the "<owner>-<repo>-<sha>/" prefix
                try:
                    path = safe_path(rel)
                except PatchError:
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                try:
                    out[path] = handle.read().decode("utf-8").replace("\r\n", "\n")
                except UnicodeDecodeError:
                    continue
        return out

    # -- writing ---------------------------------------------------------------------------------------------
    def open_pull_request(self, repo: str, base: str, branch: str, title: str, body: str,
                          patch: dict[str, str | None]) -> dict[str, Any]:
        """Commit `patch` on a new branch off `base` and open a pull request. Returns the PR object."""
        if not self.token:
            raise GitHubError(401, "a token with contents and pull-request write access is required")
        head = self._call("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
        base_tree = self._call("GET", f"/repos/{repo}/git/commits/{head}")["tree"]["sha"]
        entries = []
        for path, content in sorted(patch.items()):
            path = safe_path(path)
            if content is None:
                entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
                continue
            blob = self._call("POST", f"/repos/{repo}/git/blobs",
                              {"content": base64.b64encode(content.encode("utf-8")).decode("ascii"), "encoding": "base64"})
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        tree = self._call("POST", f"/repos/{repo}/git/trees", {"base_tree": base_tree, "tree": entries})
        commit = self._call("POST", f"/repos/{repo}/git/commits", {"message": title, "tree": tree["sha"], "parents": [head]})
        self._call("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        return self._call("POST", f"/repos/{repo}/pulls", {"title": title, "head": branch, "base": base, "body": body})


def pr_body(task_source: str, receipt: dict[str, Any], chain_head: str) -> str:
    """The pull request text: what was measured, and how to check it."""
    tests = receipt.get("tests") or {}
    checks = "\n".join(f"- [{'x' if ok else ' '}] {name}" for name, ok in receipt.get("checks", []))
    lines = [f"Fixes {task_source}" if task_source else "", "",
             "### Evidence receipt",
             "This patch was accepted by Foreman's gate on its own measurements, not on the worker's report.", "",
             f"- worker: `{receipt['worker']}`, attempt {receipt['attempt']}",
             f"- base tree `{str(receipt['base_tree'])[:16]}`, patch `{receipt['patch'][:16]}`",
             f"- clean-sandbox run: {tests.get('passed', '?')} of {tests.get('total', '?')} tests passed "
             f"(digest `{str(receipt['tests_digest'])[:16]}`)",
             f"- files changed: {', '.join(f'`{p}`' for p in receipt['changed_files'])}", "", checks, "",
             f"Receipt `{receipt['hash']}`" + ("  \nSignature `" + receipt["sig"] + "`" if receipt.get("sig") else ""),
             f"Chain head at the time of this pull request: `{chain_head}`", "",
             "Check it: `foreman verify --db <run database> --run " + receipt["run_id"] + " --anchor " + chain_head +
             " --replay`"]
    return "\n".join(lines).strip() + "\n"
