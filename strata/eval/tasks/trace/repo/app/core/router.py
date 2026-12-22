ROUTES = {}


def route(method, path):
    def register(function):
        ROUTES[(method, path)] = function
        return function
    return register
