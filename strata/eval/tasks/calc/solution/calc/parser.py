from .tokens import CalcError, tokenize

FUNCTIONS = {"min": (min, None), "max": (max, None), "abs": (abs, 1)}


def evaluate(text, variables=None):
    variables = {} if variables is None else variables
    tokens = tokenize(text)
    i = 0

    def peek():
        return tokens[i]

    def take(value=None):
        nonlocal i
        token = tokens[i]
        if value is not None and token[1] != value:
            raise CalcError("expected " + value, token[2])
        i += 1
        return token

    def expression():
        value = term()
        while peek()[1] in ("+", "-"):
            if take()[1] == "+":
                value += term()
            else:
                value -= term()
        return value

    def term():
        value = unary()
        while peek()[1] in ("*", "/", "%"):
            _, op, position = take()
            right = unary()
            if op != "*" and right == 0:
                raise CalcError("division by zero", position)
            value = value * right if op == "*" else value / right if op == "/" else value % right
        return value

    def unary():
        if peek()[1] in ("-", "+"):
            op = take()[1]
            value = unary()
            return -value if op == "-" else value
        base = atom()
        if peek()[1] == "^":
            take()
            return base ** unary()
        return base

    def atom():
        kind, value, position = peek()
        if kind == "num":
            take()
            return float(value) if "." in value else int(value)
        if kind == "name":
            take()
            if peek()[1] == "(":
                if value not in FUNCTIONS:
                    raise CalcError("unknown function", position)
                take()
                args = [] if peek()[1] == ")" else [expression()]
                while peek()[1] == ",":
                    take()
                    args.append(expression())
                take(")")
                function, count = FUNCTIONS[value]
                if not args or (count and len(args) != count):
                    raise CalcError("argument count", position)
                return function(args[0]) if count else function(args)
            if value not in variables:
                raise CalcError("unknown variable", position)
            return variables[value]
        if value == "(":
            take()
            inner = expression()
            take(")")
            return inner
        raise CalcError("syntax error", position)

    target = None
    if len(tokens) > 2 and tokens[0][0] == "name" and tokens[1][1] == "=":
        if tokens[0][1] in FUNCTIONS:
            raise CalcError("cannot assign", tokens[0][2])
        target = tokens[0][1]
        i = 2
    result = expression()
    if peek()[0] != "end":
        raise CalcError("unexpected input", peek()[2])
    if target:
        variables[target] = result
    return result
