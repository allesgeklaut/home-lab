def _order(c):
    if c == "~":
        return -1
    if c == "":
        return 0
    return ord(c) if c.isalpha() else ord(c) + 256


def _part(a, b):
    i = j = 0
    while i < len(a) or j < len(b):
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            x = _order(a[i] if i < len(a) and not a[i].isdigit() else "")
            y = _order(b[j] if j < len(b) and not b[j].isdigit() else "")
            if x != y:
                return 1 if x > y else -1
            i += 1
            j += 1
        m = n = ""
        while i < len(a) and a[i].isdigit():
            m += a[i]; i += 1
        while j < len(b) and b[j].isdigit():
            n += b[j]; j += 1
        x, y = int(m or 0), int(n or 0)
        if x != y:
            return 1 if x > y else -1
    return 0


def _split(v):
    epoch, rest = v.split(":", 1) if ":" in v else ("0", v)
    upstream, revision = rest.rsplit("-", 1) if "-" in rest else (rest, "")
    return int(epoch), upstream, revision


def compare(a, b):
    x, y = _split(a), _split(b)
    if x[0] != y[0]:
        return 1 if x[0] > y[0] else -1
    return _part(x[1], y[1]) or _part(x[2], y[2])


def affected(installed, fixed):
    return compare(installed, fixed) < 0
