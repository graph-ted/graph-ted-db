"""graphiti-core 1.0 driver operations for graph-ted-db (REQ-227).

graphiti-core 1.0 requires every GraphDriver to supply 11 operation objects:
entity_node_ops, episode_node_ops, community_node_ops, saga_node_ops,
entity_edge_ops, episodic_edge_ops, community_edge_ops, has_episode_edge_ops,
next_episode_edge_ops, search_ops and graph_ops. Graphiti's public nodes and
edges namespaces and Graphiti.search call these objects.

The classes here implement those operations with the openCypher subset that
graph-ted-db runs. They send the Neo4j-dialect queries Graphiti uses, with
these adaptations:

* Entity-edge reads return the endpoints of the matched nodes (n.uuid and
  m.uuid) from a directed match, instead of startNode(e) and endNode(e),
  which graph-ted-db does not provide. A read whose match is undirected is
  split into directed matches so the stored direction is kept.
* Group deletes use DETACH DELETE or DELETE directly, because
  CALL { ... } IN TRANSACTIONS is not in the subset.
* Breadth-first search walks one hop per query, because variable-length
  paths are not in the subset.
  Breadth-first node search returns nodes in the same group as the node where
  the traversal started.
* Attribute lookup uses plain property names, because backtick-quoted
  property names are not in the subset.

GraphTedDbDriver imports this module only when the installed graphiti-core
is 1.x. Nothing in graphiti-core is patched or replaced.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from graphiti_core.driver.operations.community_edge_ops import CommunityEdgeOperations
from graphiti_core.driver.operations.community_node_ops import CommunityNodeOperations
from graphiti_core.driver.operations.entity_edge_ops import EntityEdgeOperations
from graphiti_core.driver.operations.entity_node_ops import EntityNodeOperations
from graphiti_core.driver.operations.episode_node_ops import EpisodeNodeOperations
from graphiti_core.driver.operations.episodic_edge_ops import EpisodicEdgeOperations
from graphiti_core.driver.operations.graph_ops import GraphMaintenanceOperations
from graphiti_core.driver.operations.has_episode_edge_ops import HasEpisodeEdgeOperations
from graphiti_core.driver.operations.next_episode_edge_ops import NextEpisodeEdgeOperations
from graphiti_core.driver.operations.saga_node_ops import SagaNodeOperations
from graphiti_core.driver.operations.search_ops import SearchOperations
from graphiti_core.edges import (
    CommunityEdge,
    EntityEdge,
    EpisodicEdge,
    HasEpisodeEdge,
    NextEpisodeEdge,
)
from graphiti_core.errors import EdgeNotFoundError, NodeNotFoundError
from graphiti_core.nodes import (
    CommunityNode,
    EntityNode,
    EpisodicNode,
    SagaNode,
    get_community_node_from_record,
    get_entity_node_from_record,
    get_episodic_node_from_record,
    get_saga_node_from_record,
)

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Entity-edge columns. n is the stored source and m the stored target, so every
# query that uses this text matches (n)-[e]->(m) directed.
ENTITY_EDGE_RETURN = """
    e.uuid AS uuid,
    n.uuid AS source_node_uuid,
    m.uuid AS target_node_uuid,
    e.group_id AS group_id,
    e.created_at AS created_at,
    e.name AS name,
    e.fact AS fact,
    e.episodes AS episodes,
    e.expired_at AS expired_at,
    e.valid_at AS valid_at,
    e.invalid_at AS invalid_at,
    e.reference_time AS reference_time,
    properties(e) AS attributes
"""

ENTITY_NODE_RETURN = """
    n.uuid AS uuid,
    n.name AS name,
    n.group_id AS group_id,
    n.created_at AS created_at,
    n.summary AS summary,
    labels(n) AS labels,
    properties(n) AS attributes
"""

EPISODIC_NODE_RETURN = """
    e.uuid AS uuid,
    e.name AS name,
    e.group_id AS group_id,
    e.created_at AS created_at,
    e.source AS source,
    e.source_description AS source_description,
    e.content AS content,
    e.valid_at AS valid_at,
    e.entity_edges AS entity_edges,
    e.episode_metadata AS episode_metadata
"""

COMMUNITY_NODE_RETURN = """
    c.uuid AS uuid,
    c.name AS name,
    c.group_id AS group_id,
    c.created_at AS created_at,
    c.name_embedding AS name_embedding,
    c.summary AS summary
"""

SAGA_NODE_RETURN = """
    s.uuid AS uuid,
    s.name AS name,
    s.group_id AS group_id,
    s.created_at AS created_at,
    s.summary AS summary,
    s.first_episode_uuid AS first_episode_uuid,
    s.last_episode_uuid AS last_episode_uuid,
    s.last_summarized_at AS last_summarized_at,
    s.last_summarized_episode_valid_at AS last_summarized_episode_valid_at
"""

SIMPLE_EDGE_RETURN = """
    e.uuid AS uuid,
    e.group_id AS group_id,
    n.uuid AS source_node_uuid,
    m.uuid AS target_node_uuid,
    e.created_at AS created_at
"""

ENTITY_NODE_SAVE = """
    MERGE (n:Entity {uuid: $entity_data.uuid})
    SET n:%LABELS%
    SET n = $entity_data
    WITH n CALL db.create.setNodeVectorProperty(n, "name_embedding", $entity_data.name_embedding)
    RETURN n.uuid AS uuid
"""

ENTITY_NODE_SAVE_BULK = """
    UNWIND $nodes AS node
    MERGE (n:Entity {uuid: node.uuid})
    SET n:$(node.labels)
    SET n = node
    WITH n, node CALL db.create.setNodeVectorProperty(n, "name_embedding", node.name_embedding)
    RETURN n.uuid AS uuid
"""

ENTITY_EDGE_SAVE = """
    MATCH (source:Entity {uuid: $edge_data.source_uuid})
    MATCH (target:Entity {uuid: $edge_data.target_uuid})
    MERGE (source)-[e:RELATES_TO {uuid: $edge_data.uuid}]->(target)
    SET e = $edge_data
    WITH e CALL db.create.setRelationshipVectorProperty(
        e, "fact_embedding", $edge_data.fact_embedding
    )
    RETURN e.uuid AS uuid
"""

ENTITY_EDGE_SAVE_BULK = """
    UNWIND $entity_edges AS edge
    MATCH (source:Entity {uuid: edge.source_node_uuid})
    MATCH (target:Entity {uuid: edge.target_node_uuid})
    MERGE (source)-[e:RELATES_TO {uuid: edge.uuid}]->(target)
    SET e = edge
    WITH e, edge CALL db.create.setRelationshipVectorProperty(e, "fact_embedding", edge.fact_embedding)
    RETURN edge.uuid AS uuid
"""

EPISODE_NODE_SAVE = """
    MERGE (n:Episodic {uuid: $uuid})
    SET n = {uuid: $uuid, name: $name, group_id: $group_id, source_description: $source_description, source: $source, content: $content,
    entity_edges: $entity_edges, episode_metadata: $episode_metadata, created_at: $created_at, valid_at: $valid_at}
    RETURN n.uuid AS uuid
"""

EPISODE_NODE_SAVE_BULK = """
    UNWIND $episodes AS episode
    MERGE (n:Episodic {uuid: episode.uuid})
    SET n = {uuid: episode.uuid, name: episode.name, group_id: episode.group_id, source_description: episode.source_description, source: episode.source, content: episode.content,
    entity_edges: episode.entity_edges, episode_metadata: episode.episode_metadata, created_at: episode.created_at, valid_at: episode.valid_at}
    RETURN n.uuid AS uuid
"""

EPISODIC_EDGE_SAVE = """
    MATCH (episode:Episodic {uuid: $episode_uuid})
    MATCH (node:Entity {uuid: $entity_uuid})
    MERGE (episode)-[e:MENTIONS {uuid: $uuid}]->(node)
    SET
        e.group_id = $group_id,
        e.created_at = $created_at
    RETURN e.uuid AS uuid
"""

EPISODIC_EDGE_SAVE_BULK = """
    UNWIND $episodic_edges AS edge
    MATCH (episode:Episodic {uuid: edge.source_node_uuid})
    MATCH (node:Entity {uuid: edge.target_node_uuid})
    MERGE (episode)-[e:MENTIONS {uuid: edge.uuid}]->(node)
    SET
        e.group_id = edge.group_id,
        e.created_at = edge.created_at
    RETURN e.uuid AS uuid
"""

COMMUNITY_NODE_SAVE = """
    MERGE (n:Community {uuid: $uuid})
    SET n = {uuid: $uuid, name: $name, group_id: $group_id, summary: $summary, created_at: $created_at}
    WITH n CALL db.create.setNodeVectorProperty(n, "name_embedding", $name_embedding)
    RETURN n.uuid AS uuid
"""

SAGA_NODE_SAVE = """
    MERGE (n:Saga {uuid: $uuid})
    SET n = {uuid: $uuid, name: $name, group_id: $group_id, created_at: $created_at, summary: $summary, first_episode_uuid: $first_episode_uuid, last_episode_uuid: $last_episode_uuid, last_summarized_at: $last_summarized_at, last_summarized_episode_valid_at: $last_summarized_episode_valid_at}
    RETURN n.uuid AS uuid
"""

COMMUNITY_EDGE_SAVE = """
    MATCH (community:Community {uuid: $community_uuid})
    MATCH (node {uuid: $entity_uuid})
    WHERE node:Entity OR node:Community
    MERGE (community)-[e:HAS_MEMBER {uuid: $uuid}]->(node)
    SET e = {uuid: $uuid, group_id: $group_id, created_at: $created_at}
    RETURN e.uuid AS uuid
"""

HAS_EPISODE_EDGE_SAVE = """
    MATCH (saga:Saga {uuid: $saga_uuid, group_id: $group_id})
    MATCH (episode:Episodic {uuid: $episode_uuid, group_id: $group_id})
    MERGE (saga)-[e:HAS_EPISODE {uuid: $uuid}]->(episode)
    SET
        e.group_id = $group_id,
        e.created_at = $created_at
    RETURN e.uuid AS uuid
"""

NEXT_EPISODE_EDGE_SAVE = """
    MATCH (source_episode:Episodic {uuid: $source_episode_uuid, group_id: $group_id})
    MATCH (target_episode:Episodic {uuid: $target_episode_uuid, group_id: $group_id})
    MERGE (source_episode)-[e:NEXT_EPISODE {uuid: $uuid}]->(target_episode)
    SET
        e.group_id = $group_id,
        e.created_at = $created_at
    RETURN e.uuid AS uuid
"""

NODE_DELETE = """
    MATCH (n {uuid: $uuid, group_id: $group_id})
    WHERE (n:Entity OR n:Episodic OR n:Community) AND n.group_id = $group_id
    OPTIONAL MATCH (n)-[r]-()
    WITH collect(r.uuid) AS edge_uuids, n
    DETACH DELETE n
    RETURN edge_uuids
"""


async def _run(executor: Any, tx: Any, query: str, **params: Any) -> Any:
    if tx is not None:
        return await tx.run(query, **params)
    return await executor.execute_query(query, **params)


async def _rows(executor: Any, cypher: str, **params: Any) -> list:
    records, _, _ = await executor.execute_query(cypher, **params)
    return list(records or [])


def _check_labels(labels: list[str]) -> list[str]:
    bad = [label for label in labels if not _IDENT.match(label or "")]
    if bad:
        raise ValueError(f"Invalid node label: {bad!r}")
    return labels


def _graph_safe(attributes: dict[str, Any] | None) -> dict[str, Any]:
    """Encode nested attribute values as JSON strings, as graphiti-core 1.0 does."""
    out: dict[str, Any] = {}
    for key, value in (attributes or {}).items():
        if isinstance(value, dict) or (
            isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value)
        ):
            out[key] = json.dumps(value, default=str)
        else:
            out[key] = value
    return out


_EDGE_ENDPOINT_KEYS = frozenset(
    {"source_uuid", "target_uuid", "source_node_uuid", "target_node_uuid"}
)
_EDGE_RESERVED_KEYS = _EDGE_ENDPOINT_KEYS | {
    "uuid",
    "fact",
    "fact_embedding",
    "name",
    "group_id",
    "episodes",
    "created_at",
    "expired_at",
    "valid_at",
    "invalid_at",
    "reference_time",
}


def _parse_date(value: Any) -> datetime | None:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    if value is not None and hasattr(value, "to_native"):
        return value.to_native()
    return value


def _entity_edge_from_record(record: Any) -> EntityEdge:
    attributes = dict(record["attributes"] or {})
    for key in _EDGE_RESERVED_KEYS:
        attributes.pop(key, None)
    episodes = record["episodes"]
    if episodes is None:
        episodes = []
    return EntityEdge(
        uuid=record["uuid"],
        source_node_uuid=record["source_node_uuid"],
        target_node_uuid=record["target_node_uuid"],
        fact=record["fact"],
        fact_embedding=record.get("fact_embedding"),
        name=record["name"],
        group_id=record["group_id"],
        episodes=episodes,
        created_at=_parse_date(record["created_at"]),
        expired_at=_parse_date(record["expired_at"]),
        valid_at=_parse_date(record["valid_at"]),
        invalid_at=_parse_date(record["invalid_at"]),
        reference_time=_parse_date(record.get("reference_time")),
        attributes=attributes,
    )


def _simple_edge_from_record(edge_type: type, record: Any):
    return edge_type(
        uuid=record["uuid"],
        group_id=record["group_id"],
        source_node_uuid=record["source_node_uuid"],
        target_node_uuid=record["target_node_uuid"],
        created_at=_parse_date(record["created_at"]),
    )


def _serialize_episode_metadata(metadata: dict[str, Any] | None) -> str | None:
    if metadata is None:
        return None
    return json.dumps(metadata)


def _dedupe_edges(edges: list[EntityEdge]) -> list[EntityEdge]:
    seen: set[str] = set()
    out: list[EntityEdge] = []
    for edge in edges:
        if edge.uuid in seen:
            continue
        seen.add(edge.uuid)
        out.append(edge)
    return out


class GraphTedDbEntityNodeOperations(EntityNodeOperations):
    async def save(self, executor, node: EntityNode, tx=None) -> None:
        labels = _check_labels(list(dict.fromkeys(list(node.labels) + ["Entity"])))
        entity_data: dict[str, Any] = {
            "uuid": node.uuid,
            "name": node.name,
            "name_embedding": node.name_embedding,
            "group_id": node.group_id,
            "summary": node.summary,
            "created_at": node.created_at,
        }
        entity_data.update(_graph_safe(node.attributes))
        query = ENTITY_NODE_SAVE.replace("%LABELS%", ":".join(labels))
        await _run(executor, tx, query, entity_data=entity_data)

    async def save_bulk(self, executor, nodes: list[EntityNode], tx=None) -> None:
        prepared: list[dict[str, Any]] = []
        for node in nodes:
            labels = _check_labels(list(dict.fromkeys(list(node.labels) + ["Entity"])))
            data: dict[str, Any] = {
                "uuid": node.uuid,
                "name": node.name,
                "group_id": node.group_id,
                "summary": node.summary,
                "created_at": node.created_at,
                "name_embedding": node.name_embedding,
                "labels": labels,
            }
            data.update(_graph_safe(node.attributes))
            prepared.append(data)
        if prepared:
            await _run(executor, tx, ENTITY_NODE_SAVE_BULK, nodes=prepared)

    async def delete(self, executor, node: EntityNode, tx=None) -> None:
        await _run(executor, tx, NODE_DELETE, uuid=node.uuid, group_id=node.group_id)

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Entity {group_id: $group_id}) DETACH DELETE n",
            group_id=group_id,
        )

    async def delete_by_uuids(
        self, executor, uuids: list[str], group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Entity) WHERE n.uuid IN $uuids AND n.group_id = $group_id DETACH DELETE n",
            uuids=uuids,
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str) -> EntityNode:
        rows = await _rows(
            executor,
            "MATCH (n:Entity {uuid: $uuid, group_id: $group_id}) RETURN " + ENTITY_NODE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        if not rows:
            raise NodeNotFoundError(uuid)
        return get_entity_node_from_record(rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str) -> list[EntityNode]:
        rows = await _rows(
            executor,
            "MATCH (n:Entity) WHERE n.uuid IN $uuids AND n.group_id = $group_id RETURN "
            + ENTITY_NODE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [get_entity_node_from_record(r) for r in rows]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
        with_embeddings: bool = False,
    ) -> list[EntityNode]:
        query = (
            "MATCH (n:Entity) WHERE n.group_id IN $group_ids "
            + ("AND n.uuid < $uuid " if uuid_cursor else "")
            + "RETURN "
            + ENTITY_NODE_RETURN
            + (", n.name_embedding AS name_embedding " if with_embeddings else "")
            + "ORDER BY n.uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [get_entity_node_from_record(r) for r in rows]

    async def get_by_attribute_values(
        self,
        executor,
        group_id: str,
        attributes: dict[str, Any],
        labels: list[str] | None = None,
        limit: int = 15,
    ) -> list[EntityNode]:
        # The base implementation quotes property names with backticks, which
        # the graph-ted-db subset does not accept. Plain names are used instead.
        if not attributes:
            return []
        names = list(attributes)
        bad = [n for n in names if not _IDENT.match(n or "")]
        if bad:
            raise ValueError(f"Invalid attribute name: {bad!r}")
        filtered = _check_labels([label for label in (labels or []) if label != "Entity"])
        label_query = "".join(f":{label}" for label in filtered)
        conditions = " ".join(f"AND n.{name} = $attribute_{i}" for i, name in enumerate(names))
        query = (
            f"MATCH (n:Entity{label_query}) WHERE n.group_id = $group_id {conditions} RETURN "
            + ENTITY_NODE_RETURN
            + " LIMIT $limit"
        )
        params = {f"attribute_{i}": attributes[name] for i, name in enumerate(names)}
        rows = await _rows(executor, query, group_id=group_id, limit=limit, **params)
        return [get_entity_node_from_record(r) for r in rows]

    async def load_embeddings(self, executor, node: EntityNode, group_id: str) -> None:
        rows = await _rows(
            executor,
            "MATCH (n:Entity {uuid: $uuid, group_id: $group_id}) "
            "RETURN n.name_embedding AS name_embedding",
            uuid=node.uuid,
            group_id=group_id,
        )
        if not rows:
            raise NodeNotFoundError(node.uuid)
        node.name_embedding = rows[0]["name_embedding"]

    async def load_embeddings_bulk(self, executor, nodes: list[EntityNode], group_id: str) -> None:
        rows = await _rows(
            executor,
            "MATCH (n:Entity) WHERE n.uuid IN $uuids AND n.group_id = $group_id "
            "RETURN DISTINCT n.uuid AS uuid, n.name_embedding AS name_embedding",
            uuids=[n.uuid for n in nodes],
            group_id=group_id,
        )
        found = {r["uuid"]: r["name_embedding"] for r in rows}
        for node in nodes:
            if node.uuid in found:
                node.name_embedding = found[node.uuid]


class GraphTedDbEpisodeNodeOperations(EpisodeNodeOperations):
    async def save(self, executor, node: EpisodicNode, tx=None) -> None:
        await _run(
            executor,
            tx,
            EPISODE_NODE_SAVE,
            uuid=node.uuid,
            name=node.name,
            group_id=node.group_id,
            source_description=node.source_description,
            content=node.content,
            entity_edges=node.entity_edges,
            created_at=node.created_at,
            valid_at=node.valid_at,
            source=node.source.value,
            episode_metadata=_serialize_episode_metadata(node.episode_metadata),
        )

    async def save_bulk(self, executor, nodes: list[EpisodicNode], tx=None) -> None:
        episodes = []
        for node in nodes:
            ep = dict(node)
            ep["source"] = str(ep["source"].value)
            ep.pop("labels", None)
            ep["episode_metadata"] = _serialize_episode_metadata(ep.get("episode_metadata"))
            episodes.append(ep)
        if episodes:
            await _run(executor, tx, EPISODE_NODE_SAVE_BULK, episodes=episodes)

    async def delete(self, executor, node: EpisodicNode, tx=None) -> None:
        await _run(executor, tx, NODE_DELETE, uuid=node.uuid, group_id=node.group_id)

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Episodic {group_id: $group_id}) DETACH DELETE n",
            group_id=group_id,
        )

    async def delete_by_uuids(
        self, executor, uuids: list[str], group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Episodic) WHERE n.uuid IN $uuids AND n.group_id = $group_id DETACH DELETE n",
            uuids=uuids,
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str) -> EpisodicNode:
        rows = await _rows(
            executor,
            "MATCH (e:Episodic {uuid: $uuid, group_id: $group_id}) RETURN " + EPISODIC_NODE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        rows = [r for r in rows if r["group_id"] == group_id]
        if not rows:
            raise NodeNotFoundError(uuid)
        return get_episodic_node_from_record(rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str) -> list[EpisodicNode]:
        rows = await _rows(
            executor,
            "MATCH (e:Episodic) WHERE e.uuid IN $uuids AND e.group_id = $group_id RETURN DISTINCT "
            + EPISODIC_NODE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [get_episodic_node_from_record(r) for r in rows if r["group_id"] == group_id]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
    ) -> list[EpisodicNode]:
        query = (
            "MATCH (e:Episodic) WHERE e.group_id IN $group_ids "
            + ("AND e.uuid < $uuid " if uuid_cursor else "")
            + "RETURN DISTINCT "
            + EPISODIC_NODE_RETURN
            + " ORDER BY uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [get_episodic_node_from_record(r) for r in rows]

    async def get_by_entity_node_uuid(
        self, executor, entity_node_uuid: str, group_id: str
    ) -> list[EpisodicNode]:
        rows = await _rows(
            executor,
            "MATCH (e:Episodic)-[r:MENTIONS]->(n:Entity {uuid: $entity_node_uuid}) "
            "WHERE e.group_id = $group_id AND n.group_id = $group_id RETURN DISTINCT "
            + EPISODIC_NODE_RETURN,
            entity_node_uuid=entity_node_uuid,
            group_id=group_id,
        )
        return [get_episodic_node_from_record(r) for r in rows]

    async def retrieve_episodes(
        self,
        executor,
        reference_time: datetime,
        last_n: int = 3,
        source: str | None = None,
        saga: str | None = None,
        *,
        group_ids: list[str],
    ) -> list[EpisodicNode]:
        source_clause = "AND e.source = $source " if source else ""
        if saga is not None and group_ids:
            query = (
                "MATCH (s:Saga {name: $saga_name, group_id: $group_id})-[:HAS_EPISODE]->(e:Episodic) "
                "WHERE e.valid_at <= $reference_time "
                + source_clause
                + "RETURN "
                + EPISODIC_NODE_RETURN
                + " ORDER BY e.valid_at DESC LIMIT $num_episodes"
            )
            rows = await _rows(
                executor,
                query,
                saga_name=saga,
                group_id=group_ids[0],
                reference_time=reference_time,
                source=source,
                num_episodes=last_n,
            )
        else:
            query = (
                "MATCH (e:Episodic) WHERE e.valid_at <= $reference_time "
                "AND e.group_id IN $group_ids "
                + source_clause
                + "RETURN "
                + EPISODIC_NODE_RETURN
                + " ORDER BY e.valid_at DESC LIMIT $num_episodes"
            )
            rows = await _rows(
                executor,
                query,
                reference_time=reference_time,
                group_ids=group_ids,
                source=source,
                num_episodes=last_n,
            )
        return [get_episodic_node_from_record(r) for r in rows]


class GraphTedDbEntityEdgeOperations(EntityEdgeOperations):
    async def save(self, executor, edge: EntityEdge, tx=None) -> None:
        edge_data: dict[str, Any] = {
            "uuid": edge.uuid,
            "source_uuid": edge.source_node_uuid,
            "target_uuid": edge.target_node_uuid,
            "name": edge.name,
            "fact": edge.fact,
            "fact_embedding": edge.fact_embedding,
            "group_id": edge.group_id,
            "episodes": edge.episodes,
            "created_at": edge.created_at,
            "expired_at": edge.expired_at,
            "valid_at": edge.valid_at,
            "invalid_at": edge.invalid_at,
            "reference_time": edge.reference_time,
        }
        attrs = _graph_safe(edge.attributes)
        edge_data.update({k: v for k, v in attrs.items() if k not in _EDGE_ENDPOINT_KEYS})
        await _run(executor, tx, ENTITY_EDGE_SAVE, edge_data=edge_data)

    async def save_bulk(self, executor, edges: list[EntityEdge], tx=None) -> None:
        prepared = []
        for edge in edges:
            data: dict[str, Any] = {
                "uuid": edge.uuid,
                "source_node_uuid": edge.source_node_uuid,
                "target_node_uuid": edge.target_node_uuid,
                "name": edge.name,
                "fact": edge.fact,
                "fact_embedding": edge.fact_embedding,
                "group_id": edge.group_id,
                "episodes": edge.episodes,
                "created_at": edge.created_at,
                "expired_at": edge.expired_at,
                "valid_at": edge.valid_at,
                "invalid_at": edge.invalid_at,
                "reference_time": edge.reference_time,
            }
            attrs = _graph_safe(edge.attributes)
            data.update({k: v for k, v in attrs.items() if k not in _EDGE_ENDPOINT_KEYS})
            prepared.append(data)
        if prepared:
            await _run(executor, tx, ENTITY_EDGE_SAVE_BULK, entity_edges=prepared)

    async def delete(self, executor, edge: EntityEdge, tx=None) -> None:
        await _run(
            executor,
            tx,
            "MATCH (n)-[e:MENTIONS|RELATES_TO|HAS_MEMBER {uuid: $uuid, group_id: $group_id}]->(m) "
            "DELETE e",
            uuid=edge.uuid,
            group_id=edge.group_id,
        )

    async def delete_by_uuids(self, executor, uuids: list[str], group_id: str, tx=None) -> None:
        await _run(
            executor,
            tx,
            "MATCH (n)-[e:MENTIONS|RELATES_TO|HAS_MEMBER]->(m) "
            "WHERE e.uuid IN $uuids AND e.group_id = $group_id DELETE e",
            uuids=uuids,
            group_id=group_id,
        )

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH ()-[r:RELATES_TO]->() WHERE r.group_id = $group_id DELETE r",
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str) -> EntityEdge:
        rows = await _rows(
            executor,
            "MATCH (n:Entity)-[e:RELATES_TO {uuid: $uuid, group_id: $group_id}]->(m:Entity) RETURN "
            + ENTITY_EDGE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        rows = [r for r in rows if r["group_id"] == group_id]
        if not rows:
            raise EdgeNotFoundError(uuid)
        return _entity_edge_from_record(rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str) -> list[EntityEdge]:
        if not uuids:
            return []
        rows = await _rows(
            executor,
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity) "
            "WHERE e.uuid IN $uuids AND e.group_id = $group_id RETURN " + ENTITY_EDGE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [_entity_edge_from_record(r) for r in rows if r["group_id"] == group_id]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
        with_embeddings: bool = False,
    ) -> list[EntityEdge]:
        query = (
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity) WHERE e.group_id IN $group_ids "
            + ("AND e.uuid < $uuid " if uuid_cursor else "")
            + "RETURN "
            + ENTITY_EDGE_RETURN
            + (", e.fact_embedding AS fact_embedding " if with_embeddings else "")
            + " ORDER BY e.uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [_entity_edge_from_record(r) for r in rows]

    async def get_between_nodes(
        self, executor, source_node_uuid: str, target_node_uuid: str, group_id: str
    ) -> list[EntityEdge]:
        rows = await _rows(
            executor,
            "MATCH (n:Entity {uuid: $source_node_uuid})-[e:RELATES_TO]->"
            "(m:Entity {uuid: $target_node_uuid}) "
            "WHERE e.group_id = $group_id RETURN " + ENTITY_EDGE_RETURN,
            source_node_uuid=source_node_uuid,
            target_node_uuid=target_node_uuid,
            group_id=group_id,
        )
        return [_entity_edge_from_record(r) for r in rows]

    async def get_by_node_uuid(self, executor, node_uuid: str, group_id: str) -> list[EntityEdge]:
        # Upstream matches undirected and reads startNode/endNode. Here each
        # direction is matched separately, with n as the stored source and m
        # as the stored target, so endpoints keep their stored direction.
        outgoing = await _rows(
            executor,
            "MATCH (n:Entity {uuid: $node_uuid})-[e:RELATES_TO]->(m:Entity) "
            "WHERE e.group_id = $group_id RETURN " + ENTITY_EDGE_RETURN,
            node_uuid=node_uuid,
            group_id=group_id,
        )
        incoming = await _rows(
            executor,
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity {uuid: $node_uuid}) "
            "WHERE e.group_id = $group_id RETURN " + ENTITY_EDGE_RETURN,
            node_uuid=node_uuid,
            group_id=group_id,
        )
        return _dedupe_edges([_entity_edge_from_record(r) for r in outgoing + incoming])

    async def load_embeddings(self, executor, edge: EntityEdge, group_id: str) -> None:
        rows = await _rows(
            executor,
            "MATCH (n:Entity)-[e:RELATES_TO {uuid: $uuid, group_id: $group_id}]->(m:Entity) "
            "RETURN e.fact_embedding AS fact_embedding",
            uuid=edge.uuid,
            group_id=group_id,
        )
        if not rows:
            raise EdgeNotFoundError(edge.uuid)
        edge.fact_embedding = rows[0]["fact_embedding"]

    async def load_embeddings_bulk(self, executor, edges: list[EntityEdge], group_id: str) -> None:
        rows = await _rows(
            executor,
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity) "
            "WHERE e.uuid IN $edge_uuids AND e.group_id = $group_id "
            "RETURN DISTINCT e.uuid AS uuid, e.fact_embedding AS fact_embedding",
            edge_uuids=[e.uuid for e in edges],
            group_id=group_id,
        )
        found = {r["uuid"]: r["fact_embedding"] for r in rows}
        for edge in edges:
            if edge.uuid in found:
                edge.fact_embedding = found[edge.uuid]


class _DirectedEdgeOperations:
    """Shared body for MENTIONS, HAS_MEMBER, HAS_EPISODE and NEXT_EPISODE edges."""

    edge_type: type
    relationship_type: str
    source_label: str
    target_label: str
    source_param: str
    target_param: str
    save_query: str

    def _match(self, extra: str = "") -> str:
        return (
            f"MATCH (n:{self.source_label})-[e:{self.relationship_type}{extra}]->"
            f"(m:{self.target_label})"
        )

    async def save(self, executor, edge, tx=None) -> None:
        await _run(
            executor,
            tx,
            self.save_query,
            **{
                self.source_param: edge.source_node_uuid,
                self.target_param: edge.target_node_uuid,
                "uuid": edge.uuid,
                "group_id": edge.group_id,
                "created_at": edge.created_at,
            },
        )

    async def save_bulk(self, executor, edges, tx=None) -> None:
        for edge in edges:
            await self.save(executor, edge, tx=tx)

    async def delete(self, executor, edge, tx=None) -> None:
        await _run(
            executor,
            tx,
            self._match(" {uuid: $uuid, group_id: $group_id}") + " DELETE e",
            uuid=edge.uuid,
            group_id=edge.group_id,
        )

    async def delete_by_uuids(self, executor, uuids: list[str], group_id: str, tx=None) -> None:
        await _run(
            executor,
            tx,
            self._match() + " WHERE e.uuid IN $uuids AND e.group_id = $group_id DELETE e",
            uuids=uuids,
            group_id=group_id,
        )

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            f"MATCH (:{self.source_label})-[r:{self.relationship_type}]->(:{self.target_label}) "
            "WHERE r.group_id = $group_id DELETE r",
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str):
        rows = await _rows(
            executor,
            self._match(" {uuid: $uuid, group_id: $group_id}") + " RETURN " + SIMPLE_EDGE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        if not rows:
            raise EdgeNotFoundError(uuid)
        return _simple_edge_from_record(self.edge_type, rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str):
        rows = await _rows(
            executor,
            self._match()
            + " WHERE e.uuid IN $uuids AND e.group_id = $group_id RETURN "
            + SIMPLE_EDGE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [_simple_edge_from_record(self.edge_type, r) for r in rows]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
    ):
        query = (
            self._match()
            + " WHERE e.group_id IN $group_ids "
            + ("AND e.uuid < $uuid " if uuid_cursor else "")
            + "RETURN "
            + SIMPLE_EDGE_RETURN
            + " ORDER BY e.uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [_simple_edge_from_record(self.edge_type, r) for r in rows]


_BROAD_EDGE_DELETE = (
    "MATCH (n)-[e:MENTIONS|RELATES_TO|HAS_MEMBER {uuid: $uuid, group_id: $group_id}]->(m) DELETE e"
)
_BROAD_EDGE_DELETE_UUIDS = (
    "MATCH (n)-[e:MENTIONS|RELATES_TO|HAS_MEMBER]->(m) "
    "WHERE e.uuid IN $uuids AND e.group_id = $group_id DELETE e"
)


class GraphTedDbEpisodicEdgeOperations(_DirectedEdgeOperations, EpisodicEdgeOperations):
    edge_type = EpisodicEdge
    relationship_type = "MENTIONS"
    source_label = "Episodic"
    target_label = "Entity"
    source_param = "episode_uuid"
    target_param = "entity_uuid"
    save_query = EPISODIC_EDGE_SAVE

    async def save_bulk(self, executor, edges: list[EpisodicEdge], tx=None) -> None:
        if not edges:
            return
        records = [edge.model_dump() for edge in edges]
        await _run(executor, tx, EPISODIC_EDGE_SAVE_BULK, episodic_edges=records)

    async def delete(self, executor, edge: EpisodicEdge, tx=None) -> None:
        await _run(executor, tx, _BROAD_EDGE_DELETE, uuid=edge.uuid, group_id=edge.group_id)

    async def delete_by_uuids(self, executor, uuids: list[str], group_id: str, tx=None) -> None:
        await _run(executor, tx, _BROAD_EDGE_DELETE_UUIDS, uuids=uuids, group_id=group_id)

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH ()-[r:MENTIONS]->() WHERE r.group_id = $group_id DELETE r",
            group_id=group_id,
        )


class GraphTedDbCommunityEdgeOperations(_DirectedEdgeOperations, CommunityEdgeOperations):
    edge_type = CommunityEdge
    relationship_type = "HAS_MEMBER"
    source_label = "Community"
    target_label = ""
    source_param = "community_uuid"
    target_param = "entity_uuid"
    save_query = COMMUNITY_EDGE_SAVE

    def _match(self, extra: str = "") -> str:
        return f"MATCH (n:Community)-[e:HAS_MEMBER{extra}]->(m)"

    async def delete(self, executor, edge: CommunityEdge, tx=None) -> None:
        await _run(executor, tx, _BROAD_EDGE_DELETE, uuid=edge.uuid, group_id=edge.group_id)

    async def delete_by_uuids(self, executor, uuids: list[str], group_id: str, tx=None) -> None:
        await _run(executor, tx, _BROAD_EDGE_DELETE_UUIDS, uuids=uuids, group_id=group_id)

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH ()-[r:HAS_MEMBER]->() WHERE r.group_id = $group_id DELETE r",
            group_id=group_id,
        )


class GraphTedDbHasEpisodeEdgeOperations(_DirectedEdgeOperations, HasEpisodeEdgeOperations):
    edge_type = HasEpisodeEdge
    relationship_type = "HAS_EPISODE"
    source_label = "Saga"
    target_label = "Episodic"
    source_param = "saga_uuid"
    target_param = "episode_uuid"
    save_query = HAS_EPISODE_EDGE_SAVE


class GraphTedDbNextEpisodeEdgeOperations(_DirectedEdgeOperations, NextEpisodeEdgeOperations):
    edge_type = NextEpisodeEdge
    relationship_type = "NEXT_EPISODE"
    source_label = "Episodic"
    target_label = "Episodic"
    source_param = "source_episode_uuid"
    target_param = "target_episode_uuid"
    save_query = NEXT_EPISODE_EDGE_SAVE


class GraphTedDbCommunityNodeOperations(CommunityNodeOperations):
    async def save(self, executor, node: CommunityNode, tx=None) -> None:
        await _run(
            executor,
            tx,
            COMMUNITY_NODE_SAVE,
            uuid=node.uuid,
            name=node.name,
            group_id=node.group_id,
            summary=node.summary,
            name_embedding=node.name_embedding,
            created_at=node.created_at,
        )

    async def save_bulk(self, executor, nodes: list[CommunityNode], tx=None) -> None:
        for node in nodes:
            await self.save(executor, node, tx=tx)

    async def delete(self, executor, node: CommunityNode, tx=None) -> None:
        await _run(executor, tx, NODE_DELETE, uuid=node.uuid, group_id=node.group_id)

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Community {group_id: $group_id}) DETACH DELETE n",
            group_id=group_id,
        )

    async def delete_by_uuids(
        self, executor, uuids: list[str], group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Community) WHERE n.uuid IN $uuids AND n.group_id = $group_id DETACH DELETE n",
            uuids=uuids,
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str) -> CommunityNode:
        rows = await _rows(
            executor,
            "MATCH (c:Community {uuid: $uuid, group_id: $group_id}) RETURN "
            + COMMUNITY_NODE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        if not rows:
            raise NodeNotFoundError(uuid)
        return get_community_node_from_record(rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str) -> list[CommunityNode]:
        rows = await _rows(
            executor,
            "MATCH (c:Community) WHERE c.uuid IN $uuids AND c.group_id = $group_id RETURN "
            + COMMUNITY_NODE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [get_community_node_from_record(r) for r in rows]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
    ) -> list[CommunityNode]:
        query = (
            "MATCH (c:Community) WHERE c.group_id IN $group_ids "
            + ("AND c.uuid < $uuid " if uuid_cursor else "")
            + "RETURN "
            + COMMUNITY_NODE_RETURN
            + " ORDER BY c.uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [get_community_node_from_record(r) for r in rows]

    async def load_name_embedding(self, executor, node: CommunityNode, group_id: str) -> None:
        rows = await _rows(
            executor,
            "MATCH (c:Community {uuid: $uuid, group_id: $group_id}) "
            "RETURN c.name_embedding AS name_embedding",
            uuid=node.uuid,
            group_id=group_id,
        )
        if not rows:
            raise NodeNotFoundError(node.uuid)
        node.name_embedding = rows[0]["name_embedding"]


class GraphTedDbSagaNodeOperations(SagaNodeOperations):
    async def save(self, executor, node: SagaNode, tx=None) -> None:
        await _run(
            executor,
            tx,
            SAGA_NODE_SAVE,
            uuid=node.uuid,
            name=node.name,
            group_id=node.group_id,
            created_at=node.created_at,
            summary=node.summary,
            first_episode_uuid=node.first_episode_uuid,
            last_episode_uuid=node.last_episode_uuid,
            last_summarized_at=node.last_summarized_at,
            last_summarized_episode_valid_at=node.last_summarized_episode_valid_at,
        )

    async def save_bulk(self, executor, nodes: list[SagaNode], tx=None) -> None:
        for node in nodes:
            await self.save(executor, node, tx=tx)

    async def delete(self, executor, node: SagaNode, tx=None) -> None:
        await _run(
            executor,
            tx,
            "MATCH (n:Saga {uuid: $uuid, group_id: $group_id}) DETACH DELETE n",
            uuid=node.uuid,
            group_id=node.group_id,
        )

    async def delete_by_group_id(
        self, executor, group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor, tx, "MATCH (n:Saga {group_id: $group_id}) DETACH DELETE n", group_id=group_id
        )

    async def delete_by_uuids(
        self, executor, uuids: list[str], group_id: str, tx=None, batch_size: int = 100
    ) -> None:
        del batch_size
        await _run(
            executor,
            tx,
            "MATCH (n:Saga) WHERE n.uuid IN $uuids AND n.group_id = $group_id DETACH DELETE n",
            uuids=uuids,
            group_id=group_id,
        )

    async def get_by_uuid(self, executor, uuid: str, group_id: str) -> SagaNode:
        rows = await _rows(
            executor,
            "MATCH (s:Saga {uuid: $uuid, group_id: $group_id}) RETURN " + SAGA_NODE_RETURN,
            uuid=uuid,
            group_id=group_id,
        )
        if not rows:
            raise NodeNotFoundError(uuid)
        return get_saga_node_from_record(rows[0])

    async def get_by_uuids(self, executor, uuids: list[str], group_id: str) -> list[SagaNode]:
        rows = await _rows(
            executor,
            "MATCH (s:Saga) WHERE s.uuid IN $uuids AND s.group_id = $group_id RETURN "
            + SAGA_NODE_RETURN,
            uuids=uuids,
            group_id=group_id,
        )
        return [get_saga_node_from_record(r) for r in rows]

    async def get_by_group_ids(
        self,
        executor,
        group_ids: list[str],
        limit: int | None = None,
        uuid_cursor: str | None = None,
    ) -> list[SagaNode]:
        query = (
            "MATCH (s:Saga) WHERE s.group_id IN $group_ids "
            + ("AND s.uuid < $uuid " if uuid_cursor else "")
            + "RETURN "
            + SAGA_NODE_RETURN
            + " ORDER BY s.uuid DESC "
            + ("LIMIT $limit" if limit is not None else "")
        )
        rows = await _rows(executor, query, group_ids=group_ids, uuid=uuid_cursor, limit=limit)
        return [get_saga_node_from_record(r) for r in rows]


class GraphTedDbSearchOperations(SearchOperations):
    """Search operations with edge reads in the n.uuid / m.uuid form.

    Node, episode and community searches are inherited unchanged. Edge
    fulltext and similarity searches are the inherited queries with the
    endpoint columns changed. Breadth-first searches walk hop by hop.
    """

    async def edge_fulltext_search(
        self, driver, query: str, search_filter, group_ids=None, limit=10
    ) -> list[EntityEdge]:
        from graphiti_core.search.search_filters import edge_search_filter_query_constructor
        from graphiti_core.search.search_utils_helpers import fulltext_query

        fuzzy_query = fulltext_query(query, group_ids, driver)
        if fuzzy_query == "":
            return []
        filter_queries, filter_params = edge_search_filter_query_constructor(search_filter)
        if group_ids is not None:
            filter_queries.append("e.group_id IN $group_ids")
            filter_params["group_ids"] = group_ids
        filter_query = " WHERE " + " AND ".join(filter_queries) if filter_queries else ""
        text = (
            'CALL db.index.fulltext.queryRelationships("edge_name_and_fact", $query, {limit: $limit}) '
            "YIELD relationship AS rel, score "
            "MATCH (n:Entity)-[e:RELATES_TO {uuid: rel.uuid}]->(m:Entity) "
            + filter_query
            + " WITH e, score, n, m RETURN "
            + ENTITY_EDGE_RETURN
            + " ORDER BY score DESC LIMIT $limit"
        )
        rows = await _rows(driver, text, query=fuzzy_query, limit=limit, **filter_params)
        return [_entity_edge_from_record(r) for r in rows]

    async def edge_similarity_search(
        self,
        driver,
        search_vector: list[float],
        search_filter,
        group_ids=None,
        limit: int = 10,
        min_score: float = 0.6,
    ) -> list[EntityEdge]:
        from graphiti_core.search.search_filters import edge_search_filter_query_constructor

        filter_queries, filter_params = edge_search_filter_query_constructor(search_filter)
        if group_ids is not None:
            filter_queries.append("e.group_id IN $group_ids")
            filter_params["group_ids"] = group_ids
        filter_query = " WHERE " + " AND ".join(filter_queries) if filter_queries else ""
        text = (
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity) "
            + filter_query
            + " WITH DISTINCT e, n, m, "
            "vector.similarity.cosine(e.fact_embedding, $search_vector) AS score "
            "WHERE score > $min_score RETURN "
            + ENTITY_EDGE_RETURN
            + " ORDER BY score DESC LIMIT $limit"
        )
        rows = await _rows(
            driver,
            text,
            search_vector=search_vector,
            limit=limit,
            min_score=min_score,
            **filter_params,
        )
        return [_entity_edge_from_record(r) for r in rows]

    async def _walk(
        self,
        driver,
        origins: list[str],
        depth: int,
        *,
        by_origin_group: bool = False,
    ) -> list[dict[str, Any]]:
        """Breadth-first walk over outgoing RELATES_TO and MENTIONS edges.

        Returns one record per traversed relationship on paths of 1..depth hops:
        edge uuid, relationship type, target uuid, whether the target is an
        Entity, and the origin and target group ids. With by_origin_group, the
        origin group is that of the node where the traversal started, and each
        path carries that group through every hop.
        """
        traversed: list[dict[str, Any]] = []
        frontier = list(dict.fromkeys(origins))
        seen = set(frontier)
        carried: dict[Any, list[Any]] = {}
        seen_groups: set[tuple[Any, Any]] = set()
        for hop in range(max(depth, 0)):
            if not frontier:
                break
            source_field = "origin.uuid AS source, " if by_origin_group else ""
            rows = await _rows(
                driver,
                "UNWIND $frontier AS origin_uuid "
                "MATCH (origin {uuid: origin_uuid})-[r:RELATES_TO|MENTIONS]->(t) "
                "RETURN " + source_field + "r.uuid AS edge, type(r) AS rel_type, "
                "t.uuid AS target, labels(t) AS target_labels, "
                "origin.group_id AS origin_group, t.group_id AS target_group",
                frontier=frontier,
            )
            nxt: list[str] = []
            next_carried: dict[Any, list[Any]] = {}
            if by_origin_group and hop == 0:
                for row in rows:
                    seen_groups.add((row["source"], row["origin_group"]))
            for row in rows:
                if by_origin_group and hop > 0:
                    groups = carried[row["source"]]
                else:
                    groups = [row["origin_group"]]
                for group in groups:
                    traversed.append(
                        {
                            "edge": row["edge"],
                            "rel_type": row["rel_type"],
                            "target": row["target"],
                            "target_is_entity": "Entity" in (row["target_labels"] or []),
                            "origin_group": group,
                            "target_group": row["target_group"],
                        }
                    )
                    target = row["target"]
                    if by_origin_group:
                        key = (target, group)
                        if key not in seen_groups:
                            seen_groups.add(key)
                            if target not in next_carried:
                                next_carried[target] = []
                                nxt.append(target)
                            next_carried[target].append(group)
                    elif target not in seen:
                        seen.add(target)
                        nxt.append(target)
            frontier = nxt
            carried = next_carried
        return traversed

    async def node_bfs_search(
        self,
        driver,
        bfs_origin_node_uuids,
        search_filter,
        bfs_max_depth: int,
        group_ids=None,
        limit: int = 10,
    ) -> list[EntityNode]:
        from graphiti_core.search.search_filters import node_search_filter_query_constructor

        if not bfs_origin_node_uuids or bfs_max_depth < 1:
            return []
        traversed = await self._walk(
            driver, list(bfs_origin_node_uuids), bfs_max_depth, by_origin_group=True
        )
        candidates = sorted(
            {
                t["target"]
                for t in traversed
                if t["target_is_entity"] and t["origin_group"] == t["target_group"]
            }
        )
        if not candidates:
            return []
        filter_queries, filter_params = node_search_filter_query_constructor(search_filter)
        if group_ids is not None:
            filter_queries.append("n.group_id IN $group_ids")
            filter_params["group_ids"] = group_ids
        text = (
            "MATCH (n:Entity) WHERE n.uuid IN $candidates "
            + (" AND " + " AND ".join(filter_queries) if filter_queries else "")
            + " RETURN "
            + ENTITY_NODE_RETURN
            + " LIMIT $limit"
        )
        rows = await _rows(driver, text, candidates=candidates, limit=limit, **filter_params)
        return [get_entity_node_from_record(r) for r in rows]

    async def edge_bfs_search(
        self,
        driver,
        bfs_origin_node_uuids,
        bfs_max_depth: int,
        search_filter,
        group_ids=None,
        limit: int = 10,
    ) -> list[EntityEdge]:
        from graphiti_core.search.search_filters import edge_search_filter_query_constructor

        if not bfs_origin_node_uuids:
            return []
        traversed = await self._walk(driver, list(bfs_origin_node_uuids), bfs_max_depth)
        edge_uuids = sorted(
            {
                t["edge"]
                for t in traversed
                if t["rel_type"] == "RELATES_TO" and t["target_is_entity"]
            }
        )
        if not edge_uuids:
            return []
        filter_queries, filter_params = edge_search_filter_query_constructor(search_filter)
        if group_ids is not None:
            filter_queries.append("e.group_id IN $group_ids")
            filter_params["group_ids"] = group_ids
        text = (
            "MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity) WHERE e.uuid IN $edge_uuids "
            + (" AND " + " AND ".join(filter_queries) if filter_queries else "")
            + " RETURN DISTINCT "
            + ENTITY_EDGE_RETURN
            + " LIMIT $limit"
        )
        rows = await _rows(driver, text, edge_uuids=edge_uuids, limit=limit, **filter_params)
        return [_entity_edge_from_record(r) for r in rows]


class GraphTedDbGraphMaintenanceOperations(GraphMaintenanceOperations):
    async def build_indices_and_constraints(self, executor, delete_existing: bool = False) -> None:
        # graph-ted-db keeps its own indexes; Graphiti's index DDL is a no-op here.
        if delete_existing:
            await self.delete_all_indexes(executor)

    async def delete_all_indexes(self, executor) -> None:
        return None

    async def add_nodes_and_edges_bulk(
        self, driver, tx, episodes, episodic_edges, nodes, edges
    ) -> None:
        for episode in episodes:
            episode["episode_metadata"] = _serialize_episode_metadata(
                episode.get("episode_metadata")
            )
        await tx.run(EPISODE_NODE_SAVE_BULK, episodes=episodes)
        if nodes:
            for node in nodes:
                _check_labels(list(node.get("labels") or ["Entity"]))
            await tx.run(ENTITY_NODE_SAVE_BULK, nodes=nodes)
        await tx.run(
            EPISODIC_EDGE_SAVE_BULK,
            episodic_edges=[edge.model_dump() for edge in episodic_edges],
        )
        await tx.run(ENTITY_EDGE_SAVE_BULK, entity_edges=edges)

    async def update_entity_nodes_bulk(self, driver, tx, nodes: list[dict]) -> None:
        await tx.run(
            ENTITY_NODE_SAVE_BULK.replace("MERGE (n:Entity {uuid: ", "MATCH (n:Entity {uuid: "),
            nodes=nodes,
        )

    async def update_entity_edges_bulk(self, driver, tx, edges: list[dict]) -> None:
        await tx.run(
            ENTITY_EDGE_SAVE_BULK.replace(
                "MERGE (source)-[e:RELATES_TO", "MATCH (source)-[e:RELATES_TO"
            ),
            entity_edges=edges,
        )


class GraphTedDbOperations:
    """The 11 operation objects for one driver."""

    def __init__(self) -> None:
        self.entity_node_ops = GraphTedDbEntityNodeOperations()
        self.episode_node_ops = GraphTedDbEpisodeNodeOperations()
        self.community_node_ops = GraphTedDbCommunityNodeOperations()
        self.saga_node_ops = GraphTedDbSagaNodeOperations()
        self.entity_edge_ops = GraphTedDbEntityEdgeOperations()
        self.episodic_edge_ops = GraphTedDbEpisodicEdgeOperations()
        self.community_edge_ops = GraphTedDbCommunityEdgeOperations()
        self.has_episode_edge_ops = GraphTedDbHasEpisodeEdgeOperations()
        self.next_episode_edge_ops = GraphTedDbNextEpisodeEdgeOperations()
        self.search_ops = GraphTedDbSearchOperations()
        self.graph_ops = GraphTedDbGraphMaintenanceOperations()
