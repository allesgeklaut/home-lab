"""A small spreadsheet engine, see SPEC.md."""

import re

TOKEN = re.compile(r"\s*(?:(#REF!)|(\d+(?:\.\d+)?)|([A-Za-z]+\d+)|([A-Za-z]+)|(<>|<=|>=|[-+*/^=<>(),:]))")
REF = re.compile(r"([A-Za-z])([1-9]\d*)")
NUMBER = re.compile(r"-?\d+(\.\d+)?")
FUNCTIONS = {"SUM", "MIN", "MAX", "AVERAGE", "COUNT", "IF"}
LEVELS = [("=", "<>", "<", "<=", ">", ">="), ("+", "-"), ("*", "/"), ("^",)]


class Failure(Exception):
    pass


def split(ref):
    match = REF.fullmatch(ref)
    if not match:
        raise ValueError(f"bad reference {ref}")
    return match[1].upper(), int(match[2])


def tokenize(text):
    tokens, position = [], 0
    text = text.rstrip()
    while position < len(text):
        match = TOKEN.match(text, position)
        if not match:
            raise ValueError("bad formula")
        kind = ("lost", "num", "ref", "name", "sym")[match.lastindex - 1]
        tokens.append((kind, match[match.lastindex], match.start(match.lastindex), match.end()))
        position = match.end()
    return tokens


class Parser:
    def __init__(self, text):
        self.tokens, self.at = tokenize(text), 0

    def peek(self):
        return self.tokens[self.at][1] if self.at < len(self.tokens) else None

    def kind(self):
        return self.tokens[self.at][0] if self.at < len(self.tokens) else None

    def take(self):
        if self.at >= len(self.tokens):
            raise ValueError("unexpected end")
        self.at += 1
        return self.tokens[self.at - 1][1]

    def need(self, symbol):
        if self.take() != symbol:
            raise ValueError(f"expected {symbol}")

    def binary(self, level=0):
        if level == len(LEVELS):
            return self.unary()
        node = self.binary(level + 1)
        while self.peek() in LEVELS[level]:
            operator = self.take()
            node = ("op", operator, node, self.binary(level + 1))
        return node

    def unary(self):
        if self.peek() == "-":
            self.take()
            return ("neg", self.unary())
        kind, value = self.kind(), self.take()
        if value == "(":
            node = self.binary()
            self.need(")")
            return node
        if kind == "num":
            return ("num", float(value))
        if kind == "lost":
            return ("lost",)
        if kind == "ref":
            return ("ref", split(value))
        if kind == "name" and value.upper() in FUNCTIONS:
            name = value.upper()
            self.need("(")
            arguments = [self.argument(name)]
            while self.peek() == ",":
                self.take()
                arguments.append(self.argument(name))
            self.need(")")
            if name == "IF" and len(arguments) != 3:
                raise ValueError("IF needs three arguments")
            return ("call", name, arguments)
        raise ValueError("bad formula")

    def argument(self, function):
        next_one = self.tokens[self.at + 1][1] if self.at + 1 < len(self.tokens) else None
        if function != "IF" and self.kind() == "ref" and next_one == ":":
            start = split(self.take())
            self.take()
            if self.kind() != "ref":
                raise ValueError("bad range")
            end = split(self.take())
            if start[0] > end[0] or start[1] > end[1]:
                raise ValueError("bad range")
            return ("range", start, end)
        return self.binary()


def parse(text):
    parser = Parser(text)
    node = parser.binary()
    if parser.at != len(parser.tokens):
        raise ValueError("trailing text")
    return node


def cells(start, end):
    return ((chr(c), r) for c in range(ord(start[0]), ord(end[0]) + 1)
            for r in range(start[1], end[1] + 1))


def references(node):
    kind = node[0]
    if kind == "ref":
        yield node[1]
    elif kind == "range":
        yield from cells(node[1], node[2])
    elif kind == "neg":
        yield from references(node[1])
    elif kind == "op":
        yield from references(node[2])
        yield from references(node[3])
    elif kind == "call":
        for argument in node[2]:
            yield from references(argument)


class Sheet:
    def __init__(self):
        self.text, self.tree, self.value = {}, {}, {}
        self.uses, self.used_by = {}, {}

    def set(self, ref, content):
        key = split(ref)
        tree = parse(content[1:]) if content.startswith("=") else None
        self._store(key, content, tree)
        self._recalculate([key])

    def _store(self, key, content, tree):
        for other in self.uses.pop(key, ()):
            self.used_by[other].discard(key)
        self.tree.pop(key, None)
        self.value.pop(key, None)
        if content == "":
            self.text.pop(key, None)
            return
        self.text[key] = content
        if tree is not None:
            self.tree[key] = tree
            self.uses[key] = set(references(tree))
            for other in self.uses[key]:
                self.used_by.setdefault(other, set()).add(key)
        elif NUMBER.fullmatch(content):
            self.value[key] = float(content)
        else:
            self.value[key] = content

    def get(self, ref):
        value = self.value.get(split(ref))
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value

    def raw(self, ref):
        return self.text.get(split(ref), "")

    def _recalculate(self, changed):
        affected, pending = set(changed), list(changed)
        while pending:
            for other in self.used_by.get(pending.pop(), ()):
                if other not in affected:
                    affected.add(other)
                    pending.append(other)
        # Tarjan without recursion: components come out with their inputs first.
        index, low, stack, on_stack, counter = {}, {}, [], set(), 0
        for root in affected:
            if root in index:
                continue
            work = [(root, iter(self.uses.get(root, ())))]
            index[root] = low[root] = counter
            counter += 1
            stack.append(root)
            on_stack.add(root)
            while work:
                node, edges = work[-1]
                for other in edges:
                    if other not in affected:
                        continue
                    if other not in index:
                        index[other] = low[other] = counter
                        counter += 1
                        stack.append(other)
                        on_stack.add(other)
                        work.append((other, iter(self.uses.get(other, ()))))
                        break
                    if other in on_stack:
                        low[node] = min(low[node], index[other])
                else:
                    work.pop()
                    if work:
                        parent = work[-1][0]
                        low[parent] = min(low[parent], low[node])
                    if low[node] == index[node]:
                        component = []
                        while True:
                            member = stack.pop()
                            on_stack.discard(member)
                            component.append(member)
                            if member == node:
                                break
                        cycle = len(component) > 1 or node in self.uses.get(node, ())
                        for member in component:
                            if member in self.tree:
                                self.value[member] = "#CYCLE!" if cycle else self._result(member)

    def _result(self, key):
        try:
            return self._number(self.tree[key])
        except Failure as failure:
            return failure.args[0]
        except OverflowError:
            return "#VALUE!"

    def _number(self, node):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "lost":
            raise Failure("#REF!")
        if kind == "ref":
            value = self.value.get(node[1])
            if value is None:
                return 0.0
            if isinstance(value, str):
                raise Failure(value if value.startswith("#") and node[1] in self.tree else "#VALUE!")
            return value
        if kind == "neg":
            return -self._number(node[1])
        if kind == "op":
            a, b, operator = self._number(node[2]), self._number(node[3]), node[1]
            if operator == "/":
                if b == 0:
                    raise Failure("#DIV/0!")
                return a / b
            if operator == "^":
                try:
                    result = a ** b
                except ZeroDivisionError:
                    raise Failure("#DIV/0!") from None
                if isinstance(result, complex):
                    raise Failure("#VALUE!")
                return result
            return float({"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                          "=": lambda: a == b, "<>": lambda: a != b, "<": lambda: a < b,
                          "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b}[operator]())
        _, name, arguments = node
        if name == "IF":
            return self._number(arguments[1] if self._number(arguments[0]) else arguments[2])
        numbers = []
        for argument in arguments:
            if argument[0] in ("ref", "range"):
                keys = [argument[1]] if argument[0] == "ref" else cells(argument[1], argument[2])
                for key in keys:
                    value = self.value.get(key)
                    if isinstance(value, float):
                        numbers.append(value)
                    elif isinstance(value, str) and key in self.tree and value.startswith("#"):
                        raise Failure(value)
            else:
                numbers.append(self._number(argument))
        if name == "SUM":
            return float(sum(numbers))
        if name == "COUNT":
            return float(len(numbers))
        if name == "AVERAGE":
            if not numbers:
                raise Failure("#DIV/0!")
            return sum(numbers) / len(numbers)
        return (min if name == "MIN" else max)(numbers, default=0.0)

    def insert_row(self, row):
        def move(start, end):
            return (start + (start >= row), end + (end >= row))

        self._move(move, lambda r: r + (r >= row))

    def delete_row(self, row):
        def move(start, end):
            if start == end == row:
                return None
            return (start - (start > row), end - (end >= row))

        self._move(move, lambda r: None if r == row else r - (r > row))

    def _move(self, span, place):
        contents = {}
        for (column, row), text in self.text.items():
            if (column, row) in self.tree:
                text = "=" + rewrite(text[1:], span)
            if place(row) is not None:
                contents[column, place(row)] = text
        self.text, self.tree, self.value, self.uses, self.used_by = {}, {}, {}, {}, {}
        for key, text in contents.items():
            self._store(key, text, parse(text[1:]) if text.startswith("=") else None)
        self._recalculate(list(contents))


def rewrite(text, span):
    """The formula with every reference and range moved by span(first row, last row)."""
    tokens = tokenize(text)
    out, done, i = [], 0, 0
    while i < len(tokens):
        kind, value, start, end = tokens[i]
        if kind != "ref":
            i += 1
            continue
        first, last, used = split(value), split(value), 1
        if i + 2 < len(tokens) and tokens[i + 1][1] == ":":
            last, end, used = split(tokens[i + 2][1]), tokens[i + 2][3], 3
        rows = span(first[1], last[1])
        if rows != (first[1], last[1]):
            if rows is None:
                new = "#REF!"
            else:
                new = f"{first[0]}{rows[0]}" + (f":{last[0]}{rows[1]}" if used == 3 else "")
            out.append(text[done:start] + new)
            done = end
        i += used
    return "".join(out) + text[done:]
