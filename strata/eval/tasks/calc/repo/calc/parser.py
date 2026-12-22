from .tokens import tokenize


def evaluate(text, variables=None):
    tokens = tokenize(text)

    def expression():
        value = term()
        while tokens and tokens[0] in "+-":
            if tokens.pop(0) == "+":
                value += term()
            else:
                value -= term()
        return value

    def term():
        value = atom()
        while tokens and tokens[0] in "*/":
            if tokens.pop(0) == "*":
                value *= atom()
            else:
                value /= atom()
        return value

    def atom():
        token = tokens.pop(0)
        if token == "(":
            value = expression()
            tokens.pop(0)
            return value
        return int(token)

    return expression()
