SUBSCRIBERS = {}


def subscribe(name):
    def register(function):
        SUBSCRIBERS.setdefault(name, []).append(function)
        return function
    return register


def publish(name, **data):
    for function in SUBSCRIBERS.get(name, ()):
        function(**data)
