"""graphiti-core 1.0 driver operations on graph-ted-db (REQ-227).

Skipped when graphiti-core 1.x is not installed, so the base test run stays
dependency-free. The confirmed-write flow test uses a local hash embedder and
a model client that fails if called, so it makes 0 model calls and costs $0.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
from datetime import datetime, timezone
from pathlib import Path

import pytest

from graph_ted_db.store import init_graph


def _graphiti_1_installed() -> bool:
    try:
        version = importlib.metadata.version("graphiti-core")
    except importlib.metadata.PackageNotFoundError:
        return False
    return int(version.split(".")[0]) >= 1


pytestmark = pytest.mark.skipif(
    not _graphiti_1_installed(), reason="graphiti-core 1.x not installed"
)

GROUP = "confirmed-writes-test"
DIM = 16

OPS = (
    "entity_node_ops",
    "episode_node_ops",
    "community_node_ops",
    "saga_node_ops",
    "entity_edge_ops",
    "episodic_edge_ops",
    "community_edge_ops",
    "has_episode_edge_ops",
    "next_episode_edge_ops",
    "search_ops",
    "graph_ops",
)


def _driver(tmp_path: Path):
    from graph_ted_db.driver.graphiti import GraphTedDbDriver

    root = tmp_path / "g"
    init_graph(root, name="g")
    return GraphTedDbDriver(root)


def test_driver_supplies_all_eleven_ops(tmp_path):
    driver = _driver(tmp_path)
    from graph_ted_db.driver.graphiti import GraphTedDbDriver

    assert not getattr(GraphTedDbDriver, "__abstractmethods__", frozenset())
    for name in OPS:
        assert getattr(driver, name) is not None, name
    assert len(OPS) == 11


def test_edge_reads_use_node_uuid_form_and_keep_direction(tmp_path):
    from graph_ted_db.driver import ops

    assert "startNode" not in ops.ENTITY_EDGE_RETURN
    assert "endNode" not in ops.ENTITY_EDGE_RETURN
    assert "n.uuid AS source_node_uuid" in ops.ENTITY_EDGE_RETURN
    assert "m.uuid AS target_node_uuid" in ops.ENTITY_EDGE_RETURN


class _HashEmbedder:
    """Deterministic local embedder. No network, no cost."""

    calls = 0

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [b / 255.0 for b in digest[:DIM]]

    async def create(self, input_data):
        type(self).calls += 1
        if isinstance(input_data, str):
            return self._vec(input_data)
        if isinstance(input_data, list) and input_data and isinstance(input_data[0], str):
            return self._vec(" ".join(input_data))
        return self._vec(str(input_data))

    async def create_batch(self, input_data_list):
        return [await self.create(text) for text in input_data_list]


def _counting_runtime(counter: dict):
    from graphiti_core.cross_encoder.client import CrossEncoderClient
    from graphiti_core.llm_client.client import LLMClient
    from graphiti_core.llm_client.llm_runtime import LLMRuntime
    from graphiti_core.llm_client.prompt_config import LLMTransport

    class NoModelCalls(LLMClient):
        def __init__(self):
            super().__init__(None)

        async def _generate_response(
            self, messages, response_model=None, max_tokens=None, model_size=None, *, model=None
        ):
            counter["llm"] += 1
            raise AssertionError("model call during confirmed write")

    class NoRerank(CrossEncoderClient):
        async def rank(self, query, passages):
            counter["rerank"] += 1
            raise AssertionError("cross encoder call during confirmed write")

    runtime = LLMRuntime(model=LLMTransport(NoModelCalls()).model("no-model"))
    return runtime, NoRerank()


def test_confirmed_write_flow_on_graph_ted_db(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHITI_TELEMETRY_ENABLED", "false")
    asyncio.run(_flow(tmp_path))


async def _flow(tmp_path: Path):
    from graphiti_core import Graphiti
    from graphiti_core.edges import EntityEdge, EpisodicEdge
    from graphiti_core.embedder.client import EmbedderClient
    from graphiti_core.nodes import EntityNode, EpisodeType, EpisodicNode
    from graphiti_core.search.search_filters import (
        ComparisonOperator,
        DateFilter,
        SearchFilters,
    )

    class LocalEmbedder(_HashEmbedder, EmbedderClient):
        pass

    counter = {"llm": 0, "rerank": 0}
    runtime, cross = _counting_runtime(counter)
    driver = _driver(tmp_path)
    embedder = LocalEmbedder()
    g = Graphiti(
        graph_driver=driver,
        embedder=embedder,
        cross_encoder=cross,
        llm_runtime=runtime,
    )
    await g.build_indices_and_constraints()

    t_march = datetime(2026, 3, 1, tzinfo=timezone.utc)
    t_sept = datetime(2026, 9, 1, tzinfo=timezone.utc)
    now = datetime(2027, 1, 1, 22, 0, tzinfo=timezone.utc)

    ep1 = EpisodicNode(
        name="episode-1",
        group_id=GROUP,
        source=EpisodeType.text,
        source_description="confirmed note",
        content="Mira Solen works at Harbor Finch Co.",
        valid_at=t_march,
        entity_edges=[],
    )
    await g.nodes.episode.save(ep1)

    mira = EntityNode(name="Mira Solen", group_id=GROUP, labels=["Entity", "Person"])
    harbor = EntityNode(name="Harbor Finch Co.", group_id=GROUP, labels=["Entity", "Organization"])
    cedar = EntityNode(name="Cedar Vale Ltd.", group_id=GROUP, labels=["Entity", "Organization"])
    for node in (mira, harbor, cedar):
        await g.nodes.entity.save(node)
        assert node.name_embedding, node.name

    fact1 = EntityEdge(
        group_id=GROUP,
        source_node_uuid=mira.uuid,
        target_node_uuid=harbor.uuid,
        name="WORKS_AT",
        fact="Mira Solen works at Harbor Finch Co.",
        created_at=now,
        valid_at=t_march,
        episodes=[ep1.uuid],
    )
    await g.edges.entity.save(fact1)
    for node in (mira, harbor):
        await g.edges.episodic.save(
            EpisodicEdge(
                group_id=GROUP,
                source_node_uuid=ep1.uuid,
                target_node_uuid=node.uuid,
                created_at=now,
            )
        )

    stored = await g.edges.entity.get_by_uuid(fact1.uuid, group_id=GROUP)
    assert stored.source_node_uuid == mira.uuid
    assert stored.target_node_uuid == harbor.uuid
    assert stored.valid_at == t_march

    # Supersede: end the old fact, then save the new one.
    old = await g.edges.entity.get_by_uuid(fact1.uuid, group_id=GROUP)
    old.invalid_at = t_sept
    old.expired_at = now
    await g.edges.entity.save(old)

    ep2 = EpisodicNode(
        name="episode-2",
        group_id=GROUP,
        source=EpisodeType.text,
        source_description="confirmed note",
        content="Mira Solen works at Cedar Vale Ltd.",
        valid_at=t_sept,
        entity_edges=[],
    )
    await g.nodes.episode.save(ep2)
    fact2 = EntityEdge(
        group_id=GROUP,
        source_node_uuid=mira.uuid,
        target_node_uuid=cedar.uuid,
        name="WORKS_AT",
        fact="Mira Solen works at Cedar Vale Ltd.",
        created_at=now,
        valid_at=t_sept,
        episodes=[ep2.uuid],
    )
    await g.edges.entity.save(fact2)
    for node in (mira, cedar):
        await g.edges.episodic.save(
            EpisodicEdge(
                group_id=GROUP,
                source_node_uuid=ep2.uuid,
                target_node_uuid=node.uuid,
                created_at=now,
            )
        )

    reread = await g.edges.entity.get_by_uuid(fact1.uuid, group_id=GROUP)
    assert reread.invalid_at == t_sept
    assert reread.expired_at == now
    assert reread.source_node_uuid == mira.uuid
    assert reread.target_node_uuid == harbor.uuid

    query = "Where does Mira Solen work?"

    async def facts(**kwargs):
        result = await g.search(query, group_ids=[GROUP], **kwargs)
        return sorted(edge.fact for edge in result.edges)

    both = sorted([fact1.fact, fact2.fact])
    assert await facts() == both

    current = SearchFilters(
        expired_at=[[DateFilter(comparison_operator=ComparisonOperator.is_null)]]
    )
    assert await facts(search_filters=current) == [fact2.fact]

    current_invalid = SearchFilters(
        invalid_at=[[DateFilter(comparison_operator=ComparisonOperator.is_null)]]
    )
    assert await facts(search_filters=current_invalid) == [fact2.fact]

    history = SearchFilters(
        expired_at=[[DateFilter(comparison_operator=ComparisonOperator.is_not_null)]]
    )
    assert await facts(search_filters=history) == [fact1.fact]

    as_of = datetime(2026, 6, 1, tzinfo=timezone.utc)
    as_of_filter = SearchFilters(
        valid_at=[
            [DateFilter(date=as_of, comparison_operator=ComparisonOperator.less_than_equal)],
            [DateFilter(comparison_operator=ComparisonOperator.is_null)],
        ],
        invalid_at=[
            [DateFilter(date=as_of, comparison_operator=ComparisonOperator.greater_than)],
            [DateFilter(comparison_operator=ComparisonOperator.is_null)],
        ],
    )
    assert await facts(search_filters=as_of_filter) == [fact1.fact]

    by_node = await g.edges.entity.get_by_node_uuid(harbor.uuid, group_id=GROUP)
    assert [(e.source_node_uuid, e.target_node_uuid) for e in by_node] == [(mira.uuid, harbor.uuid)]
    by_node_target = await g.edges.entity.get_by_node_uuid(mira.uuid, group_id=GROUP)
    assert sorted((e.source_node_uuid, e.target_node_uuid) for e in by_node_target) == sorted(
        [(mira.uuid, harbor.uuid), (mira.uuid, cedar.uuid)]
    )

    mentions = await g.edges.episodic.get_by_group_ids(group_ids=[GROUP])
    assert len(mentions) == 4
    episodes = await g.nodes.episode.get_by_entity_node_uuid(mira.uuid, group_id=GROUP)
    assert sorted(e.name for e in episodes) == ["episode-1", "episode-2"]

    assert counter == {"llm": 0, "rerank": 0}
    assert LocalEmbedder.calls > 0

    await g.edges.entity.delete_by_group_id(GROUP)
    await g.edges.episodic.delete_by_group_id(GROUP)
    await g.nodes.delete_by_group_id(GROUP)
    assert await g.edges.entity.get_by_group_ids(group_ids=[GROUP]) == []
    await g.close()


def test_bfs_search_walks_hops_without_variable_length_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHITI_TELEMETRY_ENABLED", "false")
    asyncio.run(_bfs(tmp_path))


async def _bfs(tmp_path: Path):
    from graphiti_core.edges import EntityEdge
    from graphiti_core.nodes import EntityNode
    from graphiti_core.search.search_filters import SearchFilters

    driver = _driver(tmp_path)
    nodes = [
        EntityNode(name=name, group_id=GROUP, labels=["Entity"], name_embedding=[0.1] * DIM)
        for name in ("A", "B", "C")
    ]
    for node in nodes:
        await driver.entity_node_ops.save(driver, node)
    a, b, c = nodes
    for src, dst in ((a, b), (b, c)):
        await driver.entity_edge_ops.save(
            driver,
            EntityEdge(
                group_id=GROUP,
                source_node_uuid=src.uuid,
                target_node_uuid=dst.uuid,
                name="REL",
                fact=f"{src.name} rel {dst.name}",
                fact_embedding=[0.1] * DIM,
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                episodes=[],
            ),
        )
    one = await driver.search_ops.node_bfs_search(
        driver, [a.uuid], SearchFilters(), 1, group_ids=[GROUP]
    )
    assert [n.name for n in one] == ["B"]
    two = await driver.search_ops.node_bfs_search(
        driver, [a.uuid], SearchFilters(), 2, group_ids=[GROUP]
    )
    assert sorted(n.name for n in two) == ["B", "C"]
    edges = await driver.search_ops.edge_bfs_search(
        driver, [a.uuid], 2, SearchFilters(), group_ids=[GROUP]
    )
    assert sorted(e.fact for e in edges) == ["A rel B", "B rel C"]
    assert all(e.source_node_uuid in {a.uuid, b.uuid} for e in edges)


def test_bfs_checks_groups_against_traversal_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("GRAPHITI_TELEMETRY_ENABLED", "false")
    asyncio.run(_bfs_cross_group(tmp_path))


async def _bfs_cross_group(tmp_path: Path):
    from graphiti_core.edges import EntityEdge
    from graphiti_core.nodes import EntityNode
    from graphiti_core.search.search_filters import SearchFilters

    driver = _driver(tmp_path)
    other = "confirmed-writes-other-group"
    nodes = {
        name: EntityNode(name=name, group_id=group, labels=["Entity"], name_embedding=[0.1] * DIM)
        for name, group in (
            ("A", GROUP),
            ("B", other),
            ("C", other),
            ("D", GROUP),
            ("E", GROUP),
        )
    }
    for node in nodes.values():
        await driver.entity_node_ops.save(driver, node)
    for src, dst in (("A", "B"), ("B", "C"), ("C", "D"), ("A", "E")):
        await driver.entity_edge_ops.save(
            driver,
            EntityEdge(
                group_id=nodes[src].group_id,
                source_node_uuid=nodes[src].uuid,
                target_node_uuid=nodes[dst].uuid,
                name="REL",
                fact=f"{src} rel {dst}",
                fact_embedding=[0.1] * DIM,
                created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                episodes=[],
            ),
        )

    async def names(starts, depth=3):
        found = await driver.search_ops.node_bfs_search(
            driver, [nodes[n].uuid for n in starts], SearchFilters(), depth
        )
        return sorted(n.name for n in found)

    # A -> B -> C -> D: D returns to A's group; C is in another group even
    # though B and C share that group.
    assert await names(["A"]) == ["D", "E"]
    assert await names(["B"], 2) == ["C"]
    assert await names(["A", "B"]) == ["C", "D", "E"]


def test_remaining_ops_round_trip_and_group_delete(tmp_path):
    asyncio.run(_remaining(tmp_path))


async def _remaining(tmp_path: Path):
    from graphiti_core.edges import CommunityEdge, EpisodicEdge, HasEpisodeEdge, NextEpisodeEdge
    from graphiti_core.nodes import CommunityNode, EntityNode, EpisodeType, EpisodicNode, SagaNode

    driver = _driver(tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    node = EntityNode(
        name="Mira Solen",
        group_id=GROUP,
        labels=["Entity", "Person"],
        attributes={"role": "analyst"},
        name_embedding=[0.1] * DIM,
    )
    await driver.entity_node_ops.save(driver, node)
    found = await driver.entity_node_ops.get_by_attribute_values(
        driver, GROUP, {"role": "analyst"}, labels=["Person"]
    )
    assert [n.uuid for n in found] == [node.uuid]
    assert found[0].attributes == {"role": "analyst"}

    episodes = [
        EpisodicNode(
            name=f"episode-{i}",
            group_id=GROUP,
            source=EpisodeType.text,
            source_description="note",
            content="text",
            valid_at=now,
            entity_edges=[],
        )
        for i in range(2)
    ]
    for episode in episodes:
        await driver.episode_node_ops.save(driver, episode)
    await driver.episodic_edge_ops.save(
        driver,
        EpisodicEdge(
            group_id=GROUP,
            source_node_uuid=episodes[0].uuid,
            target_node_uuid=node.uuid,
            created_at=now,
        ),
    )
    community = CommunityNode(name="community", group_id=GROUP, name_embedding=[0.1] * DIM)
    await driver.community_node_ops.save(driver, community)
    await driver.community_edge_ops.save(
        driver,
        CommunityEdge(
            group_id=GROUP,
            source_node_uuid=community.uuid,
            target_node_uuid=node.uuid,
            created_at=now,
        ),
    )
    saga = SagaNode(name="saga", group_id=GROUP)
    await driver.saga_node_ops.save(driver, saga)
    await driver.has_episode_edge_ops.save(
        driver,
        HasEpisodeEdge(
            group_id=GROUP,
            source_node_uuid=saga.uuid,
            target_node_uuid=episodes[0].uuid,
            created_at=now,
        ),
    )
    await driver.next_episode_edge_ops.save(
        driver,
        NextEpisodeEdge(
            group_id=GROUP,
            source_node_uuid=episodes[0].uuid,
            target_node_uuid=episodes[1].uuid,
            created_at=now,
        ),
    )

    assert len(await driver.episodic_edge_ops.get_by_group_ids(driver, [GROUP])) == 1
    members = await driver.community_edge_ops.get_by_group_ids(driver, [GROUP])
    assert [(e.source_node_uuid, e.target_node_uuid) for e in members] == [
        (community.uuid, node.uuid)
    ]
    assert (await driver.saga_node_ops.get_by_name(driver, "saga", GROUP)).uuid == saga.uuid
    assert len(await driver.has_episode_edge_ops.get_by_group_ids(driver, [GROUP])) == 1
    assert len(await driver.next_episode_edge_ops.get_by_group_ids(driver, [GROUP])) == 1

    for ops in (
        driver.entity_edge_ops,
        driver.episodic_edge_ops,
        driver.community_edge_ops,
        driver.has_episode_edge_ops,
        driver.next_episode_edge_ops,
    ):
        await ops.delete_by_group_id(driver, GROUP)
    for ops in (
        driver.entity_node_ops,
        driver.episode_node_ops,
        driver.community_node_ops,
        driver.saga_node_ops,
    ):
        await ops.delete_by_group_id(driver, GROUP)
    assert await driver.entity_node_ops.get_by_group_ids(driver, [GROUP]) == []
    assert await driver.episode_node_ops.get_by_group_ids(driver, [GROUP]) == []
    assert await driver.community_node_ops.get_by_group_ids(driver, [GROUP]) == []
    assert await driver.saga_node_ops.get_by_group_ids(driver, [GROUP]) == []
    rows, _, _ = await driver.execute_query("MATCH ()-[r]->() RETURN count(r) AS c")
    assert rows[0]["c"] == 0
