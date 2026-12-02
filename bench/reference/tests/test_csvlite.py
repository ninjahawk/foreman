from kitbag.csvlite import parse_line, parse_table, to_line


def test_parse_plain():
    assert parse_line("a,b,c") == ["a", "b", "c"]


def test_parse_quoted_separator():
    assert parse_line('a,"b,c",d') == ["a", "b,c", "d"]


def test_parse_escaped_quote():
    assert parse_line('"say ""hi""",x') == ['say "hi"', "x"]


def test_to_line_plain():
    assert to_line(["a", 1, "c"]) == "a,1,c"


def test_to_line_escapes_quote():
    assert to_line(['say "hi"', "x"]) == '"say ""hi""",x'


def test_table_basic():
    assert parse_table("name,age\nann,30\nbob,25") == [{"name": "ann", "age": "30"}, {"name": "bob", "age": "25"}]


def test_table_skips_blank_lines():
    assert parse_table("name,age\n\nann,30\n") == [{"name": "ann", "age": "30"}]
