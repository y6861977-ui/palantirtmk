"""Helpers for reading rows from a query."""

from collections.abc import Generator
from typing import Any


def iterate_and_close(query: Any) -> Generator[Any, None, None]:
    """Yield the rows of a select query and close its cursor afterwards.

    Peewee's cursor wrapper for namedtuples() stores a lambda that refers back to
    the wrapper. This reference cycle, not a suspended generator, keeps the
    cursor alive when a loop ends early: the statement stays open until the
    garbage collector runs, which can take hours. Until then every read on that
    thread sees the database as it was when the query started, and the WAL can't
    be reset. Rows as models, dicts or tuples have no such cycle.

    The cursor is closed once the generator is exhausted, closed or dropped,
    including when the loop body raises.
    """
    rows = query.execute()

    try:
        yield from rows.iterator()
    finally:
        rows.cursor.close()
