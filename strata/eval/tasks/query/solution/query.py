"""A small SQL SELECT engine over in-memory tables, see SPEC.md."""

import re

KEYWORDS = {"SELECT", "DISTINCT", "FROM", "JOIN", "INNER", "LEFT", "ON", "WHERE", "GROUP",
            "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT", "OFFSET", "AS", "AND", "OR",
            "NOT", "IS", "NULL", "IN", "LIKE", "BETWEEN"}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
TOKEN = re.compile(r"\s*(?:(\d+)|'((?:[^']|'')*)'|([A-Za-z_]\w*)|(<=|>=|!=|<>|[-+*/%=<>(),.]))")


class QueryError(ValueError):
    pass


def tokenize(sql):
    tokens, position = [], 0
    sql = sql.rstrip()
    while position < len(sql):
        match = TOKEN.match(sql, position)
        if not match:
            raise QueryError("bad character")
        number, text, word, symbol = match.groups()
        if number is not None:
            tokens.append(("lit", int(number)))
        elif text is not None:
            tokens.append(("lit", text.replace("''", "'")))
        elif word is not None:
            upper = word.upper()
            tokens.append(("kw", upper) if upper in KEYWORDS else ("name", word))
        else:
            tokens.append(("sym", symbol))
        position = match.end()
    tokens.append(("end", None))
    return tokens


class Parser:
    def __init__(self, sql):
        self.tokens, self.at = tokenize(sql), 0

    def peek(self, offset=0):
        return self.tokens[min(self.at + offset, len(self.tokens) - 1)]

    def take(self, kind, value=None):
        token = self.peek()
        if token[0] == kind and (value is None or token[1] == value):
            self.at += 1
            return token
        return None

    def need(self, kind, value=None):
        token = self.take(kind, value)
        if token is None:
            raise QueryError(f"expected {value or kind}")
        return token[1]

    def kw(self, word):
        return self.take("kw", word) is not None

    def sym(self, symbol):
        return self.take("sym", symbol) is not None

    def many(self, function):
        result = [function()]
        while self.sym(","):
            result.append(function())
        return result

    def select(self):
        self.need("kw", "SELECT")
        query = {"distinct": self.kw("DISTINCT"), "items": self.many(self.item)}
        self.need("kw", "FROM")
        query["from"], query["joins"] = self.table(), []
        while True:
            left = self.kw("LEFT")
            if left:
                self.need("kw", "JOIN")
            elif self.kw("INNER"):
                self.need("kw", "JOIN")
            elif not self.kw("JOIN"):
                break
            table = self.table()
            self.need("kw", "ON")
            query["joins"].append((left, table, self.expr()))
        query["where"] = self.expr() if self.kw("WHERE") else None
        query["group"] = []
        if self.kw("GROUP"):
            self.need("kw", "BY")
            query["group"] = self.many(self.expr)
        query["having"] = self.expr() if self.kw("HAVING") else None
        query["order"] = []
        if self.kw("ORDER"):
            self.need("kw", "BY")
            query["order"] = self.many(self.term)
        query["limit"], query["offset"] = None, 0
        if self.kw("LIMIT"):
            query["limit"] = self.number()
            if self.kw("OFFSET"):
                query["offset"] = self.number()
        self.need("end")
        return query

    def number(self):
        value = self.need("lit")
        if not isinstance(value, int):
            raise QueryError("expected a number")
        return value

    def table(self):
        name = self.need("name")
        alias = self.take("name")
        return name, alias[1] if alias else name

    def item(self):
        if self.sym("*"):
            return ("star", None), None
        if self.peek()[0] == "name" and self.peek(1) == ("sym", ".") and self.peek(2) == ("sym", "*"):
            table = self.need("name")
            self.at += 2
            return ("star", table), None
        expr = self.expr()
        return expr, self.need("name") if self.kw("AS") else None

    def term(self):
        expr = self.expr()
        if self.kw("DESC"):
            return expr, True
        self.kw("ASC")
        return expr, False

    def expr(self):
        node = self.conjunction()
        while self.kw("OR"):
            node = ("or", node, self.conjunction())
        return node

    def conjunction(self):
        node = self.negation()
        while self.kw("AND"):
            node = ("and", node, self.negation())
        return node

    def negation(self):
        return ("not", self.negation()) if self.kw("NOT") else self.equality()

    def equality(self):
        node = self.relational()
        while True:
            if self.peek()[0] == "sym" and self.peek()[1] in ("=", "!=", "<>"):
                operator = self.need("sym")
                node = ("cmp", operator, node, self.relational())
                continue
            if self.kw("IS"):
                negate = self.kw("NOT")
                self.need("kw", "NULL")
                node = ("isnull", node)
            else:
                negate = self.peek() == ("kw", "NOT") and self.peek(1)[1] in ("IN", "LIKE", "BETWEEN")
                if negate:
                    self.at += 1
                if self.kw("IN"):
                    self.need("sym", "(")
                    node = ("in", node, self.many(self.expr))
                    self.need("sym", ")")
                elif self.kw("LIKE"):
                    node = ("like", node, self.relational())
                elif self.kw("BETWEEN"):
                    low = self.relational()
                    self.need("kw", "AND")
                    high = self.relational()
                    node = ("and", ("cmp", ">=", node, low), ("cmp", "<=", node, high))
                else:
                    return node
            if negate:
                node = ("not", node)

    def relational(self):
        node = self.additive()
        while self.peek()[0] == "sym" and self.peek()[1] in ("<", "<=", ">", ">="):
            operator = self.need("sym")
            node = ("cmp", operator, node, self.additive())
        return node

    def additive(self):
        node = self.product()
        while self.peek()[0] == "sym" and self.peek()[1] in "+-":
            operator = self.need("sym")
            node = ("math", operator, node, self.product())
        return node

    def product(self):
        node = self.unary()
        while self.peek()[0] == "sym" and self.peek()[1] in "*/%":
            operator = self.need("sym")
            node = ("math", operator, node, self.unary())
        return node

    def unary(self):
        if self.sym("-"):
            return ("neg", self.unary())
        if self.sym("("):
            node = self.expr()
            self.need("sym", ")")
            return node
        token = self.peek()
        if token[0] == "lit":
            self.at += 1
            return ("lit", token[1])
        if self.kw("NULL"):
            return ("lit", None)
        name = self.need("name")
        if self.sym("("):
            function = name.upper()
            if function == "COUNT" and self.sym("*"):
                self.need("sym", ")")
                return ("agg", "COUNT", False, None)
            distinct = self.kw("DISTINCT")
            arguments = self.many(self.expr)
            self.need("sym", ")")
            if function in AGGREGATES and len(arguments) == 1:
                return ("agg", function, distinct, arguments[0])
            if function == "COALESCE" and not distinct:
                return ("coalesce", arguments)
            raise QueryError("unknown function")
        if self.sym("."):
            return ("col", name, self.need("name"))
        return ("col", None, name)


def truth(value):
    return None if value is None else value != 0


def boolean(value):
    return None if value is None else int(value)


def arithmetic(operator, a, b):
    if a is None or b is None:
        return None
    if operator == "+":
        return a + b
    if operator == "-":
        return a - b
    if operator == "*":
        return a * b
    if b == 0:
        return None
    if operator == "/":
        return abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
    return abs(a) % abs(b) * (1 if a >= 0 else -1)


COMPARE = {"=": lambda a, b: a == b, "!=": lambda a, b: a != b, "<>": lambda a, b: a != b,
           "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
           ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def resolve(scope, table, column):
    found = [offset + columns.index(column) for alias, columns, offset in scope
             if column in columns and table in (None, alias)]
    if len(found) != 1:
        raise QueryError(f"unknown or ambiguous column {column}")
    return found[0]


def build(node, scope, aggregates):
    """A function of (row, group rows) for the expression."""
    kind = node[0]

    def sub(child):
        return build(child, scope, aggregates)

    if kind == "lit":
        return lambda row, group: node[1]
    if kind == "col":
        index = resolve(scope, node[1], node[2])
        return lambda row, group: row[index]
    if kind == "neg":
        a = sub(node[1])
        return lambda r, g: None if a(r, g) is None else -a(r, g)
    if kind == "not":
        a = sub(node[1])
        return lambda r, g: None if truth(a(r, g)) is None else int(not truth(a(r, g)))
    if kind in ("and", "or"):
        a, b, decides = sub(node[1]), sub(node[2]), kind == "or"

        def logic(r, g):
            x, y = truth(a(r, g)), truth(b(r, g))
            if x is decides or y is decides:
                return int(decides)
            return None if x is None or y is None else int(not decides)
        return logic
    if kind == "cmp":
        test, a, b = COMPARE[node[1]], sub(node[2]), sub(node[3])

        def compare(r, g):
            x, y = a(r, g), b(r, g)
            return None if x is None or y is None else int(test(x, y))
        return compare
    if kind == "math":
        a, b = sub(node[2]), sub(node[3])
        return lambda r, g: arithmetic(node[1], a(r, g), b(r, g))
    if kind == "isnull":
        a = sub(node[1])
        return lambda r, g: int(a(r, g) is None)
    if kind == "in":
        a, options = sub(node[1]), [sub(n) for n in node[2]]

        def contains(r, g):
            x = a(r, g)
            values = [o(r, g) for o in options]
            if x is None:
                return None
            return 1 if x in values else None if None in values else 0
        return contains
    if kind == "like":
        a, b = sub(node[1]), sub(node[2])

        def like(r, g):
            x, pattern = a(r, g), b(r, g)
            if x is None or pattern is None:
                return None
            regex = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in pattern)
            return boolean(re.fullmatch(regex, x, re.I | re.S | re.A) is not None)
        return like
    if kind == "coalesce":
        options = [sub(n) for n in node[1]]
        return lambda r, g: next((v for v in (o(r, g) for o in options) if v is not None), None)
    if kind == "agg":
        if not aggregates:
            raise QueryError("aggregate not allowed here")
        _, name, distinct, argument = node
        if argument is None:
            return lambda r, g: len(g)
        a = build(argument, scope, False)

        def aggregate(r, g):
            values = [v for v in (a(row, None) for row in g) if v is not None]
            if distinct:
                values = list(dict.fromkeys(values))
            if name == "COUNT":
                return len(values)
            if not values:
                return None
            if name == "AVG":
                return sum(values) / len(values)
            return {"SUM": sum, "MIN": min, "MAX": max}[name](values)
        return aggregate
    raise QueryError("unexpected expression")


def has_aggregate(node):
    if isinstance(node, tuple):
        return node[:1] == ("agg",) or any(map(has_aggregate, node))
    return isinstance(node, list) and any(map(has_aggregate, node))


def conjuncts(node):
    if node[0] == "and":
        return conjuncts(node[1]) + conjuncts(node[2])
    return [node]


def side(node, scope, boundary):
    """'old' or 'new' for a plain column on one side of the join."""
    if node[0] != "col":
        return None
    return "new" if resolve(scope, node[1], node[2]) >= boundary else "old"


def join(rows, scope, left, new_rows, width, condition):
    boundary = scope[-1][2]
    test = build(condition, scope, False)
    keys = []
    for part in conjuncts(condition):
        if part[0] == "cmp" and part[1] == "=":
            sides = side(part[2], scope, boundary), side(part[3], scope, boundary)
            if set(sides) == {"old", "new"}:
                a, b = (part[2], part[3]) if sides[0] == "old" else (part[3], part[2])
                keys.append((resolve(scope, a[1], a[2]), resolve(scope, b[1], b[2]) - boundary))
    index = {}
    for new in new_rows:
        index.setdefault(tuple(new[j] for _, j in keys), []).append(new)
    result = []
    for row in rows:
        matched = False
        key = tuple(row[i] for i, _ in keys)
        for new in [] if None in key else index.get(key, []):
            joined = row + new
            if truth(test(joined, None)):
                result.append(joined)
                matched = True
        if left and not matched:
            result.append(row + (None,) * width)
    return result


def run(tables, sql):
    """Returns the result of the query as a list of tuples."""
    query = Parser(sql).select()
    scope = []

    def add(name, alias):
        if name not in tables:
            raise QueryError(f"unknown table {name}")
        columns, rows = tables[name]
        offset = sum(len(c) for _, c, _ in scope)
        scope.append((alias, list(columns), offset))
        return len(columns), [tuple(r) for r in rows]

    _, rows = add(*query["from"])
    for left, table, condition in query["joins"]:
        width, new_rows = add(*table)
        rows = join(rows, scope, left, new_rows, width, condition)
    if query["where"] is not None:
        where = build(query["where"], scope, False)
        rows = [r for r in rows if truth(where(r, None))]

    items = []
    for expr, name in query["items"]:
        if expr[0] == "star":
            chosen = [(alias, column) for alias, columns, _ in scope
                      if expr[1] in (None, alias) for column in columns]
            if not chosen:
                raise QueryError("unknown table")
            items += [(("col", alias, column), None) for alias, column in chosen]
        else:
            items.append((expr, name))
    aliases = {name: i for i, (_, name) in enumerate(items) if name}
    outputs = [build(expr, scope, True) for expr, _ in items]
    order = []
    for expr, descending in query["order"]:
        if expr[0] == "col" and expr[1] is None and expr[2] in aliases:
            order.append((aliases[expr[2]], None, descending))
        else:
            order.append((None, build(expr, scope, True), descending))

    grouped = bool(query["group"]) or has_aggregate([e for e, _ in items]) or has_aggregate(
        [e for e, _ in query["order"]])
    if grouped:
        keys = [build(e, scope, False) for e in query["group"]]
        groups = {} if keys else {(): []}
        for row in rows:
            groups.setdefault(tuple(k(row, None) for k in keys), []).append(row)
        empty = (None,) * sum(len(c) for _, c, _ in scope)
        units = [(g[0] if g else empty, g) for g in groups.values()]
        if query["having"] is not None:
            having = build(query["having"], scope, True)
            units = [(r, g) for r, g in units if truth(having(r, g))]
    else:
        units = [(row, None) for row in rows]

    result = []
    for row, group in units:
        values = tuple(o(row, group) for o in outputs)
        result.append((values, [values[i] if f is None else f(row, group) for i, f, _ in order]))
    if query["distinct"]:
        result = list({values: (values, keys) for values, keys in result}.values())
    for position in reversed(range(len(order))):
        result.sort(key=lambda r: (r[1][position] is not None, r[1][position] or 0)
                    if not isinstance(r[1][position], str) else (True, r[1][position]),
                    reverse=order[position][2])
    values = [v for v, _ in result][query["offset"]:]
    return values if query["limit"] is None else values[:query["limit"]]
