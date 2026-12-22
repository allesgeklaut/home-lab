class Sheet:
    def set(self, cell, content):
        raise NotImplementedError

    def get(self, cell):
        raise NotImplementedError

    def on_change(self, callback):
        raise NotImplementedError
