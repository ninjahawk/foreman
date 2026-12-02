import pytest

from kitbag.paths import join, normalize, relative_to


def test_normalize_dots():
    assert normalize("/a/./b//c/../d") == "/a/b/d"


def test_normalize_keeps_leading_parents():
    assert normalize("../../a") == "../../a"


def test_join_relative():
    assert join("a", "b/", "c") == "a/b/c"


def test_join_absolute_part_resets():
    assert join("a/b", "/etc", "hosts") == "/etc/hosts"


def test_relative_to_inside():
    assert relative_to("/opt/app/logs/x.log", "/opt/app") == "logs/x.log"


def test_relative_to_sibling_prefix():
    with pytest.raises(ValueError):
        relative_to("/opt/app2/x", "/opt/app")
