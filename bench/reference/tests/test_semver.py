import pytest

from kitbag.semver import bump, compare, parse


def test_parse():
    assert parse("1.20.3-rc1") == (1, 20, 3, "rc1")


def test_parse_rejects_garbage():
    with pytest.raises(ValueError):
        parse("1.2")


def test_compare_numeric():
    assert compare("1.10.0", "1.9.0") == 1 and compare("1.0.0", "1.0.0") == 0


def test_compare_release_after_prerelease():
    assert compare("1.0.0", "1.0.0-rc1") == 1


def test_bump_patch():
    assert bump("1.2.3", "patch") == "1.2.4"


def test_bump_minor_resets_patch():
    assert bump("1.2.3", "minor") == "1.3.0"


def test_bump_major_resets_rest():
    assert bump("1.2.3", "major") == "2.0.0"
