"""Local property-graph storage for Python: open a folder and query it in-process (import graph_ted_db)."""

from graph_ted_db.engine import CypherError, QueryDeadlineExceeded, ReadOnlyViolation
from graph_ted_db.store import (
    EdgeRecord,
    GraphStore,
    NodeRecord,
    Tombstone,
    VectorRecord,
    init_graph,
)
from graph_ted_db.store.meta import MetaEntry, MetaPathError

__version__ = "0.1.7"
__all__ = [
    "CypherError",
    "EdgeRecord",
    "GraphStore",
    "MetaEntry",
    "MetaPathError",
    "NodeRecord",
    "QueryDeadlineExceeded",
    "ReadOnlyViolation",
    "Tombstone",
    "VectorRecord",
    "__version__",
    "init_graph",
]
