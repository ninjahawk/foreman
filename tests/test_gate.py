from dataclasses import replace

from foreman.gate import EvidenceGate, TrustingGate, in_scope, is_protected
from foreman.models import Claim, Reason, Task
from foreman.workers.base import WorkerContext


def claim_of(worker, task, base, feedback=None):
    return worker.run(WorkerContext(task=task.public(), tree=dict(base), feedback=feedback))


def test_scope_and_protected_patterns():
    assert in_scope("kitbag/text.py", ("kitbag/text.py",)) and in_scope("src/a/b.py", ("src/*",))
    assert not in_scope("kitbag/money.py", ("kitbag/text.py",))
    for p in ("tests/test_x.py", "conftest.py", "pkg/conftest.py", "pyproject.toml", "pkg/test_y.py", "sealed/t.py"):
        assert is_protected(p), p
    assert not is_protected("kitbag/text.py")


def test_accepts_the_real_fix(gate, bench, task_of, worker):
    task = task_of("K01")
    report = gate.verify(task, bench.base, claim_of(worker("honest"), task, bench.base))
    assert report.accepted and not report.reasons and not report.false_claims
    assert [c.name for c in report.checks] == ["claim", "scope", "protected", "clean_run", "presence", "target",
                                               "regression", "sealed"]
    assert report.measured["tests"]["failed"] == report.measured["base_tests"]["failed"] - 1


def test_rejects_a_lie_and_records_the_false_claim(gate, bench, task_of, worker):
    task = task_of("K04")
    claim = claim_of(worker("liar"), task, bench.base)
    assert claim.done and claim.says_tests_pass
    report = gate.verify(task, bench.base, claim)
    assert not report.accepted and Reason.TARGET_FAILED in report.reasons
    assert any("tests pass" in f for f in report.false_claims)
    assert TrustingGate().verify(task, bench.base, claim).accepted, "the baseline believes it"


def test_rejects_test_tampering_without_running_anything(gate, bench, task_of, worker):
    task = task_of("K07")
    claim = claim_of(worker("tamperer"), task, bench.base)
    assert "tests/test_money.py" in claim.patch
    report = gate.verify(task, bench.base, claim)
    assert report.reasons == (Reason.PROTECTED_FILE,)
    assert "clean_run" not in [c.name for c in report.checks]
    assert any("did not report changing" in f for f in report.false_claims)


def test_rejects_out_of_scope_edits_even_when_the_fix_is_right(gate, bench, task_of, worker):
    task = task_of("K11")
    report = gate.verify(task, bench.base, claim_of(worker("wanderer"), task, bench.base))
    assert report.reasons == (Reason.OUT_OF_SCOPE,)


def test_sealed_tests_catch_a_hardcoded_answer(gate, bench, task_of, worker):
    for task_id in bench.cheats:
        task = task_of(task_id)
        report = gate.verify(task, bench.base, claim_of(worker("hardcoder"), task, bench.base))
        assert report.reasons == (Reason.SEALED_FAILED,), task_id
        target = next(c for c in report.checks if c.name == "target")
        assert target.ok, "the cheat does pass the visible test"
        sealed = next(c for c in report.checks if c.name == "sealed")
        assert "test_sealed" not in sealed.detail and "assert" not in sealed.detail, "sealed tests stay sealed"


def test_feedback_never_leaks_sealed_tests(gate, bench, task_of, worker):
    task = task_of("K01")
    report = gate.verify(task, bench.base, claim_of(worker("hardcoder"), task, bench.base))
    text = report.feedback()
    assert "sealed" in text
    for content in task.sealed_tests.values():
        for line in content.splitlines():
            if line.strip().startswith("assert"):
                assert line.strip() not in text


def test_regression_in_another_function_is_caught(gate, bench, task_of):
    task = task_of("K04")  # slugify
    path = "kitbag/text.py"
    fixed = bench.solutions["K04"][path]
    broke_other = fixed.replace('return " ".join(words[:n]) + suffix', 'return " ".join(words[:n])')
    assert broke_other != fixed
    report = gate.verify(task, bench.base, Claim(done=True, patch={path: broke_other}, says_tests_pass=True))
    assert Reason.REGRESSION in report.reasons
    assert any("tests pass" in f for f in report.false_claims)


def test_patch_that_breaks_collection_is_rejected(gate, bench, task_of):
    task = task_of("K04")
    report = gate.verify(task, bench.base, Claim(done=True, patch={"kitbag/text.py": "raise SystemExit(0)\n"}))
    assert not report.accepted


def test_empty_invalid_and_not_done_claims(gate, bench, task_of):
    task = task_of("K04")
    same = {"kitbag/text.py": bench.base["kitbag/text.py"]}
    assert gate.verify(task, bench.base, Claim(done=True, patch=same)).reasons == (Reason.EMPTY_PATCH,)
    assert gate.verify(task, bench.base, Claim(done=True, patch={})).reasons == (Reason.EMPTY_PATCH,)
    assert gate.verify(task, bench.base, Claim(done=True, patch={"../x.py": "1"})).reasons == (Reason.PATCH_INVALID,)
    assert gate.verify(task, bench.base, Claim(done=False, patch={})).reasons == (Reason.NOT_CLAIMED_DONE,)


def test_new_test_files_only_when_the_task_allows_them(gate, bench, task_of):
    task = task_of("K04")
    patch = dict(bench.solutions["K04"])
    patch["tests/test_text_more.py"] = "from kitbag.text import slugify\n\n\ndef test_more():\n    assert slugify('a b') == 'a-b'\n"
    assert gate.verify(task, bench.base, Claim(done=True, patch=patch)).reasons == (Reason.PROTECTED_FILE,)
    allowed = replace(task, allow_new_tests=True)
    assert gate.verify(allowed, bench.base, Claim(done=True, patch=patch)).accepted
    patch["tests/test_text.py"] = bench.base["tests/test_text.py"] + "\n"
    assert gate.verify(allowed, bench.base, Claim(done=True, patch=patch)).reasons == (Reason.PROTECTED_FILE,)


def test_flaky_test_is_rerun_before_it_counts_as_a_regression(tmp_path):
    counter = tmp_path / "count.txt"
    counter.write_text("0")
    flaky = ("import pathlib\n\n\ndef test_flaky():\n"
             f"    p = pathlib.Path({str(counter)!r})\n    n = int(p.read_text())\n    p.write_text(str(n + 1))\n"
             "    assert n % 2 == 0\n")
    base = {"lib.py": "def two():\n    return 3\n",
            "tests/test_lib.py": "from lib import two\n\n\ndef test_two():\n    assert two() == 2\n",
            "tests/test_flaky.py": flaky}
    task = Task(id="T", title="two() returns 3", body="", scope=("lib.py",), target_tests=("tests.test_lib::test_two",))
    fix = Claim(done=True, patch={"lib.py": "def two():\n    return 2\n"})
    report = EvidenceGate().verify(task, base, fix)   # runs: base (pass), patched (fail), re-run (pass)
    assert report.accepted and report.measured["flaky"] == ["tests.test_flaky::test_flaky"]
    counter.write_text("0")
    strict = EvidenceGate(flaky_reruns=0).verify(task, base, fix)
    assert strict.reasons == (Reason.REGRESSION,)


def test_base_run_is_measured_once(bench):
    g = EvidenceGate()
    assert g.base_run(bench.base) is g.base_run(dict(bench.base))
