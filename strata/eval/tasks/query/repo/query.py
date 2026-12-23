"""A small SQL SELECT engine over in-memory tables, see SPEC.md."""


class QueryError(ValueError):
    pass


def run(tables, sql):
    """Returns the result of the query as a list of tuples."""
    raise NotImplementedError
