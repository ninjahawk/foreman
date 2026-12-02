"""Posix-style path strings, no filesystem access."""


def normalize(path):
    """Collapse repeated slashes, '.' and '..'. Leading '..' of a relative path are kept."""
    absolute = path.startswith("/")
    out = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if out and out[-1] != "..":
                out.pop()
            elif not absolute:
                out.append("..")
        else:
            out.append(part)
    joined = "/".join(out)
    return "/" + joined if absolute else (joined or ".")


def join(*parts):
    """Join path parts. An absolute part discards everything before it."""
    out = ""
    for part in parts:
        if part.startswith("/") or not out:
            out = part
        elif out.endswith("/"):
            out += part
        else:
            out += "/" + part
    return normalize(out) if out else "."


def relative_to(path, base):
    """`path` relative to `base`. Raises ValueError unless path is base or inside it."""
    p, b = normalize(path).split("/"), normalize(base).split("/")
    if p[:len(b)] != b:
        raise ValueError(f"{path!r} is not under {base!r}")
    return "/".join(p[len(b):]) or "."
