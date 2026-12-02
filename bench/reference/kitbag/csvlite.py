"""A minimal CSV reader and writer."""


def parse_line(line, sep=","):
    """Split one line. Fields may be double-quoted; two quotes inside a quoted field mean one quote."""
    fields, cur, quoted, i = [], [], False, 0
    while i < len(line):
        ch = line[i]
        if quoted:
            if ch == '"':
                if i + 1 < len(line) and line[i + 1] == '"':
                    cur.append('"')
                    i += 1
                else:
                    quoted = False
            else:
                cur.append(ch)
        elif ch == '"':
            quoted = True
        elif ch == sep:
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    fields.append("".join(cur))
    return fields


def to_line(fields, sep=","):
    """Join fields into one line, quoting a field that contains the separator, a quote or a newline."""
    out = []
    for field in fields:
        field = str(field)
        if sep in field or '"' in field or "\n" in field:
            field = '"' + field.replace('"', '""') + '"'
        out.append(field)
    return sep.join(out)


def parse_table(text, sep=","):
    """The first line is the header. Returns a list of dicts. Blank lines are skipped."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    header = parse_line(lines[0], sep)
    return [dict(zip(header, parse_line(line, sep))) for line in lines[1:]]
