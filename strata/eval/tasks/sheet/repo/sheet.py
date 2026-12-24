"""A small spreadsheet engine, see SPEC.md."""


class Sheet:
    def set(self, ref, content):
        raise NotImplementedError

    def get(self, ref):
        raise NotImplementedError

    def raw(self, ref):
        raise NotImplementedError

    def insert_row(self, row):
        raise NotImplementedError

    def delete_row(self, row):
        raise NotImplementedError
