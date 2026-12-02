"""Small text helpers."""
import re


def slugify(s):
    """Lower-case, runs of non-alphanumerics become one dash, no dash at either end."""
    s = re.sub(r"[^a-z0-9]+", "-", s.lower())
    return s.strip("-")


def truncate_words(s, n, suffix="..."):
    """Keep the first n words. The suffix is added only if words were dropped."""
    words = s.split()
    if len(words) <= n:
        return " ".join(words)
    return " ".join(words[:n]) + suffix


def wrap_lines(s, width):
    """Greedy word wrap. A line may be exactly `width` long; a longer word gets its own line."""
    lines, cur = [], ""
    for w in s.split():
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= width:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines
