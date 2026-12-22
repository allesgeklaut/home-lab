DIGITS = "0123456789"
WORD = DIGITS + "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_"
SPACE = " \t\n\r\f\v"
SETS = {"d": DIGITS, "w": WORD, "s": SPACE}
PUNCT_OK = lambda c: not (c.isascii() and c.isalnum())


def parse(pattern):
    i = 0
    groups = 0
    n = len(pattern)

    def escape():
        nonlocal i
        if i >= n:
            raise ValueError("trailing backslash")
        c = pattern[i]
        i += 1
        if c in SETS:
            return ("set", lambda x, s=SETS[c]: x in s)
        if c.lower() in SETS and c.isupper():
            return ("set", lambda x, s=SETS[c.lower()]: x not in s)
        if c in "nt":
            return ("lit", "\n" if c == "n" else "\t")
        if c == "b":
            return ("bound",)
        if PUNCT_OK(c):
            return ("lit", c)
        raise ValueError("bad escape")

    def klass():
        nonlocal i
        negate = pattern[i:i + 1] == "^"
        i += negate
        tests, first = [], True
        while True:
            if i >= n:
                raise ValueError("unterminated class")
            c = pattern[i]
            if c == "]" and not first:
                i += 1
                break
            first = False
            i += 1
            low = c
            if c == "\\":
                node = escape()
                if node[0] == "set":
                    tests.append(node[1])
                    continue
                if node[0] != "lit":
                    raise ValueError("bad class")
                low = node[1]
            if pattern[i:i + 1] == "-" and pattern[i + 1:i + 2] not in ("]", ""):
                i += 1
                high = pattern[i]
                i += 1
                if high == "\\":
                    node = escape()
                    if node[0] != "lit":
                        raise ValueError("bad range")
                    high = node[1]
                if high < low:
                    raise ValueError("reversed")
                tests.append(lambda x, a=low, b=high: a <= x <= b)
            else:
                tests.append(lambda x, a=low: x == a)
        return ("set", lambda x: any(t(x) for t in tests) != negate)

    def braces():
        nonlocal i
        end = pattern.find("}", i)
        if end < 0:
            return None
        body = pattern[i + 1:end].split(",")
        if len(body) > 2 or not body[0] or any(ch not in DIGITS for part in body for ch in part):
            return None
        low = int(body[0])
        high = low if len(body) == 1 else int(body[1]) if body[1] else None
        if high is not None and high < low:
            raise ValueError("bad repeat")
        i = end + 1
        return low, high

    def alternation():
        nonlocal i
        options = [sequence()]
        while pattern[i:i + 1] == "|":
            i += 1
            options.append(sequence())
        return ("alt", options)

    def sequence():
        nonlocal i, groups
        items = []
        repeatable = False
        while i < n and pattern[i] not in "|)":
            c = pattern[i]
            bounds = None
            if c in "*+?":
                bounds = {"*": (0, None), "+": (1, None), "?": (0, 1)}[c]
                i += 1
            elif c == "{":
                bounds = braces()
            if bounds:
                if not repeatable:
                    raise ValueError("nothing to repeat")
                lazy = pattern[i:i + 1] == "?"
                i += lazy
                items[-1] = ("repeat", items[-1], bounds[0], bounds[1], lazy)
                repeatable = False
                continue
            i += 1
            repeatable = True
            if c == "(":
                number = None
                if pattern[i:i + 2] == "?:":
                    i += 2
                else:
                    number = groups
                    groups += 1
                inner = alternation()
                if pattern[i:i + 1] != ")":
                    raise ValueError("unbalanced")
                i += 1
                items.append(("group", number, inner))
            elif c == "[":
                items.append(klass())
            elif c == ".":
                items.append(("set", lambda x: x != "\n"))
            elif c in "^$":
                items.append((c,))
                repeatable = False
            elif c == "\\":
                node = escape()
                items.append(node)
                repeatable = node[0] != "bound"
            else:
                items.append(("lit", c))
        return ("seq", items)

    tree = alternation()
    if i < n:
        raise ValueError("unbalanced")
    return tree, groups


def match(node, text, pos, caps, then):
    kind = node[0]
    if kind == "lit":
        return pos < len(text) and text[pos] == node[1] and then(pos + 1, caps)
    if kind == "set":
        return pos < len(text) and node[1](text[pos]) and then(pos + 1, caps)
    if kind == "^":
        return pos == 0 and then(pos, caps)
    if kind == "$":
        return (pos == len(text) or (pos == len(text) - 1 and text[pos] == "\n")) and then(pos, caps)
    if kind == "bound":
        before = pos > 0 and text[pos - 1] in WORD
        after = pos < len(text) and text[pos] in WORD
        return before != after and then(pos, caps)
    if kind == "seq":
        def step(index, p, c):
            if index == len(node[1]):
                return then(p, c)
            return match(node[1][index], text, p, c, lambda q, d: step(index + 1, q, d))
        return step(0, pos, caps)
    if kind == "alt":
        for option in node[1]:
            found = match(option, text, pos, caps, then)
            if found:
                return found
        return False
    if kind == "group":
        number = node[1]
        def close(q, c):
            if number is not None:
                c = c[:number] + (text[pos:q],) + c[number + 1:]
            return then(q, c)
        return match(node[2], text, pos, caps, close)
    _, child, low, high, lazy = node

    def loop(count, p, c):
        def again():
            if high is not None and count >= high:
                return False
            return match(child, text, p, c, lambda q, d: (q != p or count < low) and loop(count + 1, q, d))
        if count < low:
            return again()
        if lazy:
            return then(p, c) or again()
        return again() or then(p, c)

    return loop(0, pos, caps)


def search(pattern, text):
    tree, groups = parse(pattern)
    for start in range(len(text) + 1):
        found = match(tree, text, start, (None,) * groups, lambda p, c: (start, p, c))
        if found:
            return found
    return None
