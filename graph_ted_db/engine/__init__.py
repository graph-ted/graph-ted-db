"""openCypher subset engine. Expand by registering functions and clause handlers."""

from graph_ted_db.engine.errors import CypherError
from graph_ted_db.engine.executor import QueryDeadlineExceeded, ReadOnlyViolation
from graph_ted_db.engine.functions import cypher_fn, lookup
from graph_ted_db.engine.parser import parse_query


def execute_cypher(
    store,
    query: str,
    parameters: dict | None = None,
    updated_by: str = "cypher",
    *,
    read_only: bool = False,
    deadline: float | None = None,
    max_rows: int | None = None,
) -> list[dict]:
    import time

    from graph_ted_db.engine.executor import Executor, writes_in

    deadline_at = None if deadline is None else time.monotonic() + deadline
    from graph_ted_db.engine.values import bind_vector_lookup, reset_vector_lookup

    # Load embeddings before any node view is built, so property reads see the
    # vectors stored beside the node. The lookup returns the live bucket.
    store._ensure_vector_map_unlocked()
    token = bind_vector_lookup(store._vector_bucket_unlocked)
    try:
        ast = parse_query(query)
        if read_only:
            writes = writes_in(ast)
            if writes is not None:
                raise ReadOnlyViolation(f"read-only query refused: {writes} writes")
        rows = Executor(
            store, parameters or {}, updated_by=updated_by, deadline_at=deadline_at
        ).run(ast)
        if deadline_at is not None and time.monotonic() > deadline_at:
            raise QueryDeadlineExceeded("query deadline exceeded")
        if max_rows is not None and len(rows) > max_rows:
            rows = rows[:max_rows]
        return rows
    finally:
        reset_vector_lookup(token)


__all__ = [
    "CypherError",
    "QueryDeadlineExceeded",
    "ReadOnlyViolation",
    "cypher_fn",
    "execute_cypher",
    "lookup",
    "parse_query",
]
