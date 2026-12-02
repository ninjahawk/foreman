import os

import pytest

from foreman.sandbox import PatchError, Runner, apply_patch, ids_in_file, run_tests, safe_path, tree_hash

TINY = {"lib.py": "def two():\n    return 2\n",
        "tests/test_lib.py": "from lib import two\n\n\ndef test_two():\n    assert two() == 2\n"}


@pytest.mark.parametrize("bad", ["/etc/passwd", "../x.py", "a/../../x.py", "C:\\x.py", "", ".git/config"])
def test_safe_path_refuses_escapes(bad):
    with pytest.raises(PatchError):
        safe_path(bad)


def test_safe_path_normalises():
    assert safe_path("a\\b/./c.py") == "a/b/c.py"


def test_apply_patch_reports_only_real_changes():
    tree, changed = apply_patch(TINY, {"lib.py": TINY["lib.py"], "new.py": "x = 1\n", "tests/test_lib.py": None})
    assert changed == ["new.py", "tests/test_lib.py"]
    assert "tests/test_lib.py" not in tree and tree["new.py"] == "x = 1\n"
    assert "tests/test_lib.py" in TINY, "the input tree is not modified"


def test_tree_hash_is_order_independent():
    assert tree_hash({"a": "1", "b": "2"}) == tree_hash({"b": "2", "a": "1"}) != tree_hash({"a": "1", "b": "3"})


def test_run_tests_reports_outcomes():
    run = run_tests(TINY)
    assert run.outcomes == {"tests.test_lib::test_two": "passed"} and not run.error
    broken = run_tests({**TINY, "lib.py": "def two():\n    return 3\n"})
    assert broken.outcomes == {"tests.test_lib::test_two": "failed"}
    assert run.digest != broken.digest


def test_run_tests_times_out():
    slow = {**TINY, "tests/test_lib.py": "import time\n\n\ndef test_slow():\n    time.sleep(30)\n"}
    run = run_tests(slow, timeout=2)
    assert run.timed_out and "exceeded" in run.error


def test_sandbox_does_not_inherit_secrets(monkeypatch):
    monkeypatch.setenv("FOREMAN_TEST_SECRET", "hunter2")
    probe = {"tests/test_env.py": "import os\n\n\ndef test_env():\n"
                                  "    assert 'FOREMAN_TEST_SECRET' not in os.environ\n"
                                  "    assert os.environ['HOME'] != " + repr(os.path.expanduser("~")) + "\n"}
    assert run_tests(probe).outcomes == {"tests.test_env::test_env": "passed"}


def test_import_error_shows_as_error_not_pass():
    run = run_tests({**TINY, "lib.py": "raise RuntimeError('boom')\n"})
    assert run.outcomes and all(o == "error" for o in run.outcomes.values())


def test_ids_in_file():
    outcomes = {"sealed.test_a::test_1": "passed", "sealed.test_ab::test_1": "passed", "tests.test_a::test_1": "passed"}
    assert ids_in_file("sealed/test_a.py", outcomes) == ["sealed.test_a::test_1"]


def test_docker_runner_command_is_locked_down(tmp_path):
    cmd = Runner(kind="docker", memory_mb=512).command(tmp_path / "w", tmp_path / "o")
    joined = " ".join(cmd)
    assert "--network none" in joined and "--read-only" in joined and "--cap-drop ALL" in joined
    assert f"{tmp_path / 'w'}:/repo:ro" in cmd and "--memory" in cmd


def test_missing_runner_is_an_error_not_a_pass():
    run = run_tests(TINY, runner=Runner(python="no-such-python-binary"))
    assert run.error and not run.outcomes
