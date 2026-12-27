class CycleError(Exception):
    pass


class Engine:
    def derived(self, fn):
        raise NotImplementedError

    def set(self, name, value):
        raise NotImplementedError

    def remove(self, name):
        raise NotImplementedError

    def get(self, fn, arg):
        raise NotImplementedError
