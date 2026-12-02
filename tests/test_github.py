import io
import json
import tarfile

import pytest

from foreman.github import GitHub, GitHubError, pr_body
from foreman.models import Task
from foreman.orchestrator import Orchestrator
from foreman.planner import Unplannable, plan, plan_issue, test_id
from foreman.receipts import receipts_of
from foreman.workers.base import RateLimited


class FakeGitHub:
    """Records every request and answers from a table of (method, path prefix) -> (status, headers, body)."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, body):
        path = url.replace("https://api.github.com", "")
        self.calls.append((method, path, json.loads(body) if body else None, headers))
        for (m, prefix), answer in self.routes.items():
            if m == method and path.startswith(prefix):
                status, hdrs, payload = answer
                return status, hdrs, payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return 404, {}, b'{"message": "Not Found"}'


def tarball(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("owner-repo-abc123/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_issues_skip_pull_requests_and_pass_the_label():
    fake = FakeGitHub({("GET", "/repos/o/r/issues"): (200, {}, [
        {"number": 1, "title": "bug"}, {"number": 2, "title": "a PR", "pull_request": {}}])})
    issues = GitHub(transport=fake).issues("o/r", label="foreman")
    assert [i["number"] for i in issues] == [1]
    assert "labels=foreman" in fake.calls[0][1] and "Authorization" not in fake.calls[0][3]


def test_tree_reads_text_files_and_refuses_paths_that_escape():
    blob = tarball({"src/a.py": b"x = 1\r\n", "bin/logo.png": b"\xff\xfe\x00", "../evil.py": b"boom", ".git/config": b"x"})
    fake = FakeGitHub({("GET", "/repos/o/r/tarball/main"): (200, {}, blob)})
    assert GitHub(transport=fake).tree("o/r", "main") == {"src/a.py": "x = 1\n"}


def test_rate_limit_and_errors_are_typed():
    limited = FakeGitHub({("GET", "/repos/o/r"): (403, {"X-RateLimit-Remaining": "0", "Retry-After": "7"}, {"message": "slow down"})})
    with pytest.raises(RateLimited) as exc:
        GitHub(transport=limited).default_branch("o/r")
    assert exc.value.retry_after == 7
    with pytest.raises(GitHubError, match="404"):
        GitHub(transport=FakeGitHub({})).default_branch("o/r")
    with pytest.raises(GitHubError, match="token"):
        GitHub(transport=FakeGitHub({})).open_pull_request("o/r", "main", "b", "t", "body", {"a.py": "x"})


def test_open_pull_request_commits_on_a_new_branch():
    fake = FakeGitHub({
        ("GET", "/repos/o/r/git/ref/heads/main"): (200, {}, {"object": {"sha": "HEAD"}}),
        ("GET", "/repos/o/r/git/commits/HEAD"): (200, {}, {"tree": {"sha": "TREE"}}),
        ("POST", "/repos/o/r/git/blobs"): (201, {}, {"sha": "BLOB"}),
        ("POST", "/repos/o/r/git/trees"): (201, {}, {"sha": "NEWTREE"}),
        ("POST", "/repos/o/r/git/commits"): (201, {}, {"sha": "COMMIT"}),
        ("POST", "/repos/o/r/git/refs"): (201, {}, {}),
        ("POST", "/repos/o/r/pulls"): (201, {}, {"number": 9, "html_url": "https://github.com/o/r/pull/9"}),
    })
    pr = GitHub("tok", transport=fake).open_pull_request("o/r", "main", "foreman/gh-3", "Fix slugify", "body",
                                                        {"src/a.py": "x = 2\n", "old.py": None})
    assert pr["number"] == 9
    posts = {path: body for method, path, body, _ in fake.calls if method == "POST"}
    assert posts["/repos/o/r/git/trees"]["base_tree"] == "TREE"
    assert {"path": "old.py", "mode": "100644", "type": "blob", "sha": None} in posts["/repos/o/r/git/trees"]["tree"]
    assert posts["/repos/o/r/git/commits"]["parents"] == ["HEAD"]
    assert posts["/repos/o/r/git/refs"] == {"ref": "refs/heads/foreman/gh-3", "sha": "COMMIT"}
    assert posts["/repos/o/r/pulls"]["base"] == "main" and posts["/repos/o/r/pulls"]["head"] == "foreman/gh-3"
    assert all(h["Authorization"] == "Bearer tok" for *_, h in fake.calls)


TREE = {"kitbag/text.py": "x", "tests/test_text.py": "t", "README.md": "r"}


def test_planner_reads_scope_and_tests_lines():
    issue = {"number": 7, "title": "slugify leaves a dash", "html_url": "https://github.com/o/r/issues/7",
             "body": "It breaks.\n\n**Scope:** `kitbag/text.py`, kitbag/util/*\nTests: tests/test_text.py::test_slug\nNew tests: yes\n"}
    task = plan_issue(issue, TREE)
    assert isinstance(task, Task) and task.id == "gh-7"
    assert task.scope == ("kitbag/text.py", "kitbag/util/*") and task.target_tests == ("tests.test_text::test_slug",)
    assert task.allow_new_tests and task.source.endswith("/issues/7")


def test_planner_falls_back_to_files_named_in_the_issue_but_never_to_tests():
    task = plan_issue({"number": 1, "title": "t", "body": "see `kitbag/text.py` and `tests/test_text.py` and `nope.py`"}, TREE)
    assert isinstance(task, Task) and task.scope == ("kitbag/text.py",)


def test_issue_without_a_scope_goes_to_a_human():
    tasks, skipped = plan([{"number": 1, "title": "it is slow", "body": "please fix"},
                           {"number": 2, "title": "x", "body": "Scope: ../../etc/passwd"},
                           {"number": 3, "title": "y", "body": "Scope: tests/test_text.py"},
                           {"number": 4, "title": "ok", "body": "Scope: kitbag/text.py"}], TREE)
    assert [t.id for t in tasks] == ["gh-4"]
    assert [s.issue for s in skipped] == [1, 2, 3] and all(isinstance(s, Unplannable) for s in skipped)
    assert "no scope" in skipped[0].reason and "bad scope" in skipped[1].reason and "only test" in skipped[2].reason


def test_test_id_forms():
    assert test_id("tests/test_x.py::test_a") == test_id("tests.test_x::test_a") == "tests.test_x::test_a"


def test_issue_to_pull_request_end_to_end(log, gate, bench, worker):
    """An issue written by a maintainer becomes a task, a verified patch, and a PR body carrying the receipt."""
    issue = {"number": 12, "title": "slugify leaves a dash at the end", "html_url": "https://github.com/o/r/issues/12",
             "body": 'slugify("Hello, World!") returns "hello-world-".\n\nScope: kitbag/text.py\n'
                     "Tests: tests/test_text.py::test_slugify_trailing_punctuation\n"}
    task = plan_issue(issue, bench.base)
    fixer = worker("honest")
    fixer.solutions = {**bench.solutions, "gh-12": bench.solutions["K04"]}
    run_id = Orchestrator(log, gate, [fixer], receipt_key="k").run([task], bench.base)
    receipt = receipts_of(log, run_id)[0]
    body = pr_body(task.source, receipt, receipt["hash"])
    assert "Fixes https://github.com/o/r/issues/12" in body and receipt["hash"] in body and receipt["sig"] in body
    assert "- [x] regression" in body and "`kitbag/text.py`" in body and f"--run {run_id}" in body


def test_repository_pipeline_dry_run_then_real_and_one_pr_failure_is_contained(gate, bench, worker):
    from foreman.events import EventLog
    from foreman.pipeline import run_repository

    files = {path: text.encode() for path, text in bench.base.items()}
    issues = [
        {"number": 4, "title": "slugify leaves a dash at the end", "html_url": "https://github.com/o/r/issues/4",
         "body": "Scope: kitbag/text.py\nTests: tests/test_text.py::test_slugify_trailing_punctuation"},
        {"number": 9, "title": "format_cents drops the leading zero", "html_url": "https://github.com/o/r/issues/9",
         "body": "Scope: kitbag/money.py\nTests: tests/test_money.py::test_format_small_cents"},
        {"number": 11, "title": "everything feels slow", "body": "no details"},
    ]
    routes = {
        ("GET", "/repos/o/r/tarball/main"): (200, {}, tarball(files)),
        ("GET", "/repos/o/r/issues"): (200, {}, issues),
        ("GET", "/repos/o/r/git/ref/heads/main"): (200, {}, {"object": {"sha": "HEAD"}}),
        ("GET", "/repos/o/r/git/commits/HEAD"): (200, {}, {"tree": {"sha": "TREE"}}),
        ("GET", "/repos/o/r"): (200, {}, {"default_branch": "main"}),
        ("POST", "/repos/o/r/git/blobs"): (201, {}, {"sha": "BLOB"}),
        ("POST", "/repos/o/r/git/trees"): (201, {}, {"sha": "NEWTREE"}),
        ("POST", "/repos/o/r/git/commits"): (201, {}, {"sha": "COMMIT"}),
        ("POST", "/repos/o/r/git/refs"): (201, {}, {}),
        ("POST", "/repos/o/r/pulls"): (201, {}, {"html_url": "https://github.com/o/r/pull/50"}),
    }
    fixer = worker("honest")
    fixer.solutions = {"gh-4": bench.solutions["K04"], "gh-9": bench.solutions["K09"]}

    fake = FakeGitHub(dict(routes))
    dry = run_repository(GitHub("tok", transport=fake), "o/r", [fixer], gate, EventLog())
    assert [p["task_id"] for p in dry.pull_requests] == ["gh-4", "gh-9"] and all(p["dry_run"] for p in dry.pull_requests)
    assert [u.issue for u in dry.unplannable] == [11]
    assert not [c for c in fake.calls if c[0] == "POST"], "a dry run writes nothing to GitHub"

    log = EventLog()
    real = run_repository(GitHub("tok", transport=FakeGitHub(dict(routes))), "o/r", [fixer], gate, log, dry_run=False)
    assert [p["url"] for p in real.pull_requests] == ["https://github.com/o/r/pull/50"] * 2
    assert [e.type for e in log.read(real.run_id)].count("pr.opened") == 2

    broken = dict(routes)
    broken[("POST", "/repos/o/r/pulls")] = (422, {}, {"message": "Validation Failed"})
    log = EventLog()
    failed = run_repository(GitHub("tok", transport=FakeGitHub(broken)), "o/r", [fixer], gate, log, dry_run=False)
    assert all("422" in p["error"] for p in failed.pull_requests)
    assert failed.view["totals"]["accepted"] == 2 and len(receipts_of(log, failed.run_id)) == 2, "the work is not lost"
