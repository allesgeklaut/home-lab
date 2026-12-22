import re


class CalcError(Exception):
    def __init__(self, message, position):
        super().__init__(message)
        self.position = position


PATTERN = re.compile(r"\s*(?:((?:\d+(?:\.\d*)?)|\.\d+)|([A-Za-z_]\w*)|([+\-*/%^(),=])|(\S))")


def tokenize(text):
    out = []
    for m in PATTERN.finditer(text):
        kind = m.lastindex
        value = m.group(kind)
        start = m.start(kind)
        if kind == 4:
            raise CalcError("unknown character", start)
        out.append((("num", "name", "op")[kind - 1], value, start))
    out.append(("end", "", len(text)))
    return out
