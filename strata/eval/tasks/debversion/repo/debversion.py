import re


def _key(version):
    return [int(p) if p.isdigit() else p for p in re.split(r"[.\-:+~]", version)]


def compare(a, b):
    x, y = _key(a), _key(b)
    return (x > y) - (x < y)


def affected(installed, fixed):
    return compare(installed, fixed) < 0
