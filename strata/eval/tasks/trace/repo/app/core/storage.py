FILES = {}


def put(key, data):
    FILES[key] = data


def get(key):
    return FILES.get(key)


def delete(key):
    FILES.pop(key, None)


def discard_scratch(scratch):
    scratch.clear()


def older_than(days):
    return [key for key in FILES if key.startswith("old/")]
