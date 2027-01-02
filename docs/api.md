# API reference

Public names exported by `graph_ted_db`.

!!! note
    Import these from `graph_ted_db`. Other modules in the package are internal and can change without a version note.

```python
from graph_ted_db import GraphStore, init_graph

init_graph("./my-graph", name="demo", exist_ok=True)
store = GraphStore.open("./my-graph")
```

| Name | Role |
| --- | --- |
| `GraphStore` | Open a graph folder and read or write it |
| `init_graph` | Create an empty graph folder |
| `NodeRecord` | One node version: returned by `make_node` / `get_node` / `iter_nodes`, accepted by `put_node` |
| `EdgeRecord` | One edge version: returned by `make_edge` / `get_edge` / `iter_edges`, accepted by `put_edge` |
| `VectorRecord` | An embedding for a node or edge: `get_vector` / `put_vector` |
| `Tombstone` | Deletion marker returned by `delete_node` / `delete_edge` / `delete_vector` |
| `CypherError` | Invalid query, or syntax outside the supported openCypher subset |
| `__version__` | Package version string (`graph_ted_db.__version__`) |

## GraphStore

::: graph_ted_db.GraphStore
    options:
      show_root_heading: false
      show_if_no_docstring: true
      inherited_members: true
      show_bases: false

## init_graph

::: graph_ted_db.init_graph
    options:
      show_root_heading: false

## NodeRecord

::: graph_ted_db.NodeRecord
    options:
      show_root_heading: false
      members: false

## EdgeRecord

::: graph_ted_db.EdgeRecord
    options:
      show_root_heading: false
      members: false

## VectorRecord

::: graph_ted_db.VectorRecord
    options:
      show_root_heading: false
      members: [from_floats, floats]

## Tombstone

::: graph_ted_db.Tombstone
    options:
      show_root_heading: false
      members: false

## CypherError

::: graph_ted_db.CypherError
    options:
      show_root_heading: false
      show_if_no_docstring: true

## Graphiti driver

`graph_ted_db.driver.GraphTedDbDriver` is an optional Graphiti `GraphDriver`.
It needs graphiti-core installed in the process that constructs it; the base
install of graph-ted-db does not depend on graphiti-core.

graphiti-core 1.0 requires every driver to supply 11 operation objects. The
driver supplies them from `graph_ted_db.driver.ops`:

| Property | Records |
|---|---|
| `entity_node_ops` | Entity nodes |
| `episode_node_ops` | Episodic nodes |
| `community_node_ops` | Community nodes |
| `saga_node_ops` | Saga nodes |
| `entity_edge_ops` | `RELATES_TO` facts between entities |
| `episodic_edge_ops` | `MENTIONS` links from episodes to entities |
| `community_edge_ops` | `HAS_MEMBER` links |
| `has_episode_edge_ops` | `HAS_EPISODE` links |
| `next_episode_edge_ops` | `NEXT_EPISODE` links |
| `search_ops` | Fulltext, similarity and breadth-first search |
| `graph_ops` | Index maintenance (a no-op here) and bulk writes |

Entity-edge reads return the endpoints of the matched nodes (`n.uuid` as the
source and `m.uuid` as the target) from a directed match, instead of
`startNode(e)` / `endNode(e)`. A read that matches a relationship in either
direction runs one directed match per direction, so the stored direction is
kept. Group deletes use `DETACH DELETE` or `DELETE`. Breadth-first search walks
one hop per query. Breadth-first node search returns only nodes whose group
matches the group of the node where the traversal started, at every hop. When
there are several starting nodes, each starting node is checked separately.
Attribute lookup uses plain property names.

On graphiti-core 0.x these properties are not added, and the driver behaves as
before.
