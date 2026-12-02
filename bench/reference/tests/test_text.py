from kitbag.text import slugify, truncate_words, wrap_lines


def test_slugify_basic():
    assert slugify("Hello World") == "hello-world"


def test_slugify_trailing_punctuation():
    assert slugify("Hello, World!") == "hello-world"


def test_truncate_drops_words():
    assert truncate_words("one two three four", 2) == "one two..."


def test_truncate_exact_length():
    assert truncate_words("one two three", 3) == "one two three"


def test_wrap_basic():
    assert wrap_lines("aa bb cc dd", 6) == ["aa bb", "cc dd"]


def test_wrap_exact_width():
    assert wrap_lines("abc de fgh", 6) == ["abc de", "fgh"]
