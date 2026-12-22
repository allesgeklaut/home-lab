import re
import sys

NAME = re.compile(r"[A-Z](?:[1-9]\d?)$")
TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d*)?|\.\d+)|([A-Z]+\d*)|([+\-*/(),:])|(\S))")
FUNCTIONS = {"SUM", "MIN", "MAX", "COUNT", "AVG"}


class Failed(Exception):
    pass


class Bad(Exception):
    pass


def parse(text):
    tokens = [(m.lastindex, m.group(m.lastindex)) for m in TOKEN.finditer(text)] + [(0, "")]
    i = 0

    def take(value=None):
        nonlocal i
        token = tokens[i]
        if value is not None and token[1] != value:
            raise Bad
        i += 1
        return token

    def expression():
        node = term()
        while tokens[i][1] in ("+", "-"):
            node = (take()[1], node, term())
        return node

    def term():
        node = unary()
        while tokens[i][1] in ("*", "/"):
            node = (take()[1], node, unary())
        return node

    def unary():
        if tokens[i][1] == "-":
            take()
            return ("neg", unary())
        kind, value = take()
        if kind == 1:
            return ("num", float(value))
        if value == "(":
            node = expression()
            take(")")
            return node
        if kind != 2:
            raise Bad
        if value in FUNCTIONS:
            take("(")
            args = [argument()]
            while tokens[i][1] == ",":
                take()
                args.append(argument())
            take(")")
            return ("call", value, args)
        if not NAME.match(value):
            raise Bad
        return ("ref", value)

    def argument():
        nonlocal i
        kind, value = tokens[i]
        if kind == 2 and NAME.match(value) and tokens[i + 1][1] == ":":
            i += 2
            end = take()[1]
            if not NAME.match(end):
                raise Bad
            cols = sorted((value[0], end[0]))
            rows = sorted((int(value[1:]), int(end[1:])))
            return ("range", [f"{chr(c)}{r}" for r in range(rows[0], rows[1] + 1)
                              for c in range(ord(cols[0]), ord(cols[1]) + 1)])
        return expression()

    node = expression()
    if tokens[i][0] != 0:
        raise Bad
    return node


def references(node):
    if node[0] == "ref":
        yield node[1]
    elif node[0] == "range":
        yield from node[1]
    elif node[0] == "call":
        for arg in node[2]:
            yield from references(arg)
    elif node[0] != "num":
        for child in node[1:]:
            yield from references(child)


class Sheet:
    def __init__(self):
        self.cells, self.values, self.callbacks = {}, {}, []
        sys.setrecursionlimit(20000)

    def on_change(self, callback):
        self.callbacks.append(callback)

    def get(self, cell):
        return self.values.get(cell)

    def set(self, cell, content):
        if not NAME.match(cell):
            raise ValueError(cell)
        if content == "":
            self.cells.pop(cell, None)
        elif content.startswith("="):
            try:
                self.cells[cell] = ("formula", parse(content[1:]))
            except Bad:
                self.cells[cell] = ("value", "#PARSE!")
        else:
            number = re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)", content)
            self.cells[cell] = ("value", float(content) if number else content)
        old = self.values
        self.values = self.evaluate()
        changed = sorted(c for c in set(old) | set(self.values)
                         if (old.get(c), type(old.get(c))) != (self.values.get(c), type(self.values.get(c))))
        if changed:
            for callback in self.callbacks:
                callback(changed)

    def evaluate(self):
        deps = {c: [r for r in references(n) if r in self.cells] if k == "formula" else []
                for c, (k, n) in self.cells.items()}
        users = {c: [] for c in deps}
        waiting = {}
        for c, targets in deps.items():
            waiting[c] = len(set(targets))
            for t in set(targets):
                users[t].append(c)
        ready = [c for c, n in waiting.items() if not n]
        values = {}
        while ready:
            cell = ready.pop()
            kind, node = self.cells[cell]
            if kind == "value":
                values[cell] = node
            else:
                try:
                    values[cell] = self.number(node, values)
                except Failed as error:
                    values[cell] = str(error)
            for user in users[cell]:
                waiting[user] -= 1
                if not waiting[user]:
                    ready.append(user)
        for cell in self.cells:
            values.setdefault(cell, "#CYCLE!")
        return values

    def lookup(self, cell, values):
        value = values.get(cell)
        if isinstance(value, str) and value in ("#CYCLE!", "#DIV/0!", "#PARSE!", "#VALUE!"):
            raise Failed(value)
        return value

    def number(self, node, values):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "ref":
            value = self.lookup(node[1], values)
            if isinstance(value, str):
                raise Failed("#VALUE!")
            return value or 0.0
        if kind == "neg":
            return -self.number(node[1], values)
        if kind == "call":
            found = []
            for arg in node[2]:
                if arg[0] in ("ref", "range"):
                    for cell in ([arg[1]] if arg[0] == "ref" else arg[1]):
                        value = self.lookup(cell, values)
                        if isinstance(value, float):
                            found.append(value)
                else:
                    found.append(self.number(arg, values))
            name = node[1]
            if name == "SUM":
                return float(sum(found))
            if name == "COUNT":
                return float(len(found))
            if not found:
                raise Failed("#DIV/0!")
            return {"MIN": min, "MAX": max, "AVG": lambda v: sum(v) / len(v)}[name](found)
        a, b = self.number(node[1], values), self.number(node[2], values)
        if kind == "/" and b == 0:
            raise Failed("#DIV/0!")
        return a + b if kind == "+" else a - b if kind == "-" else a * b if kind == "*" else a / b
