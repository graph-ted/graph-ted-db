"""Tests for the Graphiti public API guard (REQ-230)."""

from __future__ import annotations

import ast
import importlib.metadata
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_graphiti_api.py"
CONFIG = ROOT / "scripts" / "graphiti_api_allowlist.json"

spec = importlib.util.spec_from_file_location("check_graphiti_api", SCRIPT)
guard = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = guard
spec.loader.exec_module(guard)


class GraphitiApiGuardTests(unittest.TestCase):
    def setUp(self):
        self.config = guard.load_config(CONFIG)
        self.scanner = guard.Scanner(self.config)

    def scan(self, source):
        return self.scanner.scan_source(textwrap.dedent(source), "sample.py")

    def categories(self, source):
        return [f.category for f in self.scan(source)]

    def cli(self, root, *args):
        env = dict(os.environ)
        env.pop("GITHUB_STEP_SUMMARY", None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(root), *args],
            capture_output=True, text=True, env=env, check=False,
        )

    def test_planted_internal_import_reports_and_enforce_mode_fails(self):
        self.assertEqual(self.config["mode"], "report")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "planted.py").write_text(
                "from graphiti_core.utils.maintenance.node_operations import extract_nodes\n",
                encoding="utf-8",
            )
            report = self.cli(root)
            self.assertEqual(report.returncode, 0, report.stdout + report.stderr)
            self.assertIn("planted.py:1: [internal-import]", report.stdout)
            self.assertIn("graphiti_core.utils.maintenance.node_operations", report.stdout)

            enforced = self.cli(root, "--enforce")
            self.assertEqual(enforced.returncode, 1, enforced.stdout + enforced.stderr)
            self.assertIn("planted.py:1: [internal-import]", enforced.stdout)

            config = dict(self.config, mode="enforce")
            config_path = root / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            configured = self.cli(root, "--config", str(config_path))
            self.assertEqual(configured.returncode, 1)

            summary = root / "summary.md"
            env = dict(os.environ, GITHUB_STEP_SUMMARY=str(summary))
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--root", str(root)],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertEqual(result.returncode, 0)
            self.assertIn("planted.py", summary.read_text(encoding="utf-8"))

            (root / "planted.py").write_text("from graphiti_core import Graphiti\n",
                                             encoding="utf-8")
            clean = self.cli(root, "--enforce")
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)

    def test_allowed_modules(self):
        for module, source in self.config["allowed_modules"].items():
            with self.subTest(module=module):
                self.assertTrue(source.startswith("https://"))
                self.assertEqual(self.scan(f"import {module}\n"), [])

    def test_abstract_embedder_and_cross_encoder_packages(self):
        packages = {
            "graphiti_core.embedder": ("embedder", "EmbedderClient", "voyage"),
            "graphiti_core.cross_encoder": ("cross_encoder", "CrossEncoderClient", "bge_reranker_client"),
        }
        allowed = self.config["allowed_modules"]
        for package, (short, exported, other) in packages.items():
            with self.subTest(package=package):
                self.assertIn(package, allowed)
                self.assertIn("package `__all__` exports the abstract client base meant to be implemented", allowed[package])
                self.assertEqual(self.scan(f"from {package} import {exported}\n"), [])
                self.assertEqual(self.scan(f"import {package}\n"), [])
                for sub in ("client", other, "unlisted_module"):
                    submodule = f"{package}.{sub}"
                    self.assertNotIn(submodule, allowed)
                    self.assertEqual(self.categories(f"import {submodule}\n"), ["internal-import"])
                try:
                    dist = importlib.metadata.distribution("graphiti-core")
                except importlib.metadata.PackageNotFoundError:
                    continue
                if dist.version != "1.0.1":
                    continue
                source = Path(dist.locate_file(f"graphiti_core/{short}/__init__.py")).read_text(
                    encoding="utf-8"
                )
                exports = []
                for node in ast.parse(source).body:
                    if isinstance(node, ast.Assign) and any(
                        isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
                    ):
                        exports = ast.literal_eval(node.value)
                self.assertIn(exported, exports)

    def test_driver_extension_modules(self):
        allowed = [
            "graphiti_core.driver.driver",
            "graphiti_core.driver.operations",
            "graphiti_core.driver.operations.community_edge_ops",
            "graphiti_core.driver.operations.community_node_ops",
            "graphiti_core.driver.operations.entity_edge_ops",
            "graphiti_core.driver.operations.entity_node_ops",
            "graphiti_core.driver.operations.episode_node_ops",
            "graphiti_core.driver.operations.episodic_edge_ops",
            "graphiti_core.driver.operations.graph_ops",
            "graphiti_core.driver.operations.has_episode_edge_ops",
            "graphiti_core.driver.operations.next_episode_edge_ops",
            "graphiti_core.driver.operations.saga_node_ops",
            "graphiti_core.driver.operations.search_ops",
            "graphiti_core.driver.query_executor",
            "graphiti_core.errors",
        ]
        for module in allowed:
            with self.subTest(module=module):
                self.assertEqual(self.scan(f"import {module}\n"), [])
        for module in (
            "graphiti_core.driver.neo4j.operations",
            "graphiti_core.driver.neo4j.operations.entity_node_ops",
            "graphiti_core.driver.falkordb.operations",
            "graphiti_core.driver.falkordb.operations.entity_node_ops",
            "graphiti_core.driver.operations.episodic_edge_ops_base",
            "graphiti_core.driver.operations.graph_utils",
            "graphiti_core.driver.operations.query_runner",
            "graphiti_core.driver.operations.simple_edge_ops",
            "graphiti_core.driver.operations.unlisted_module",
        ):
            with self.subTest(module=module):
                self.assertEqual(self.categories(f"import {module}\n"), ["internal-import"])
        self.assertEqual(
            self.categories("from graphiti_core.driver.driver import GraphDriver\n"), []
        )
        self.assertEqual(
            self.categories("import graphiti_core.driver.driver as d\nd.GraphDriver = None\n"),
            ["runtime-patch"],
        )

    def test_operations_allowlist_matches_exported_abcs(self):
        # graphiti_core/driver/operations/__init__.py at getzep/graphiti v1.0.1: __all__ -> module.
        exported = {
            "CommunityEdgeOperations": "graphiti_core.driver.operations.community_edge_ops",
            "CommunityNodeOperations": "graphiti_core.driver.operations.community_node_ops",
            "EntityEdgeOperations": "graphiti_core.driver.operations.entity_edge_ops",
            "EntityNodeOperations": "graphiti_core.driver.operations.entity_node_ops",
            "EpisodeNodeOperations": "graphiti_core.driver.operations.episode_node_ops",
            "EpisodicEdgeOperations": "graphiti_core.driver.operations.episodic_edge_ops",
            "GraphMaintenanceOperations": "graphiti_core.driver.operations.graph_ops",
            "HasEpisodeEdgeOperations": "graphiti_core.driver.operations.has_episode_edge_ops",
            "NextEpisodeEdgeOperations": "graphiti_core.driver.operations.next_episode_edge_ops",
            "SagaNodeOperations": "graphiti_core.driver.operations.saga_node_ops",
            "SearchOperations": "graphiti_core.driver.operations.search_ops",
        }
        prefix = "graphiti_core.driver.operations."
        allowed = {m for m in self.config["allowed_modules"] if m.startswith(prefix)}
        self.assertEqual(len(exported), 11)
        self.assertEqual(allowed, set(exported.values()))

        try:
            dist = importlib.metadata.distribution("graphiti-core")
        except importlib.metadata.PackageNotFoundError:
            return
        if dist.version != "1.0.1":
            return
        source = Path(dist.locate_file("graphiti_core/driver/operations/__init__.py")).read_text(
            encoding="utf-8"
        )
        tree = ast.parse(source)
        actual_exports = {}
        actual_all = []
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    actual_exports[alias.asname or alias.name] = node.module
            elif isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets
            ):
                actual_all = ast.literal_eval(node.value)
        self.assertEqual({name: actual_exports[name] for name in actual_all}, exported)

    def test_internal_import_forms(self):
        cases = [
            "import graphiti_core.graphiti",
            "import graphiti_core.graphiti as g",
            "from graphiti_core.graphiti import Graphiti as G",
            "from graphiti_core import utils",
            "import graphiti_core\ngraphiti_core.utils.maintenance.node_operations",
            "import importlib\nimportlib.import_module('graphiti_core.graphiti')",
            "from importlib import import_module as load\nload('graphiti_core.graphiti')",
            "__import__('graphiti_core.graphiti')",
            "import sys\nsys.modules['graphiti_core.graphiti']",
            "import sys\nsys.modules.get('graphiti_core.graphiti')",
            "def f():\n    from graphiti_core import (\n        utils,\n    )",
        ]
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(self.categories(source), ["internal-import"])

    def test_runtime_patches_and_reflection(self):
        cases = {
            "g.EpisodeType = None": "runtime-patch",
            "alias = g\nalias.EpisodeType.save = None": "runtime-patch",
            "g.EpisodeType += 1": "runtime-patch",
            "g.EpisodeType: object = None": "runtime-patch",
            "del g.EpisodeType": "runtime-patch",
            "g.EpisodeType, other = (1, 2)": "runtime-patch",
            "g.__dict__['x'] = 1": "runtime-patch",
            "vars(g)['x'] = 1": "runtime-patch",
            "g.Registry.values.append(1)": "runtime-patch",
            "setattr(g, 'x', 1)": "runtime-patch",
            "delattr(g, 'x')": "runtime-patch",
            "setattr(g.EpisodeType, 'x', 1)": "runtime-patch",
            "monkeypatch.setattr(g, 'x', 1)": "runtime-patch",
            "getattr(g, 'EpisodeType')": "reflection",
            "getattr(g, computed_name, None)": "reflection",
        }
        for body, category in cases.items():
            with self.subTest(body=body):
                self.assertEqual(
                    self.categories("import graphiti_core.nodes as g\n" + body),
                    [category],
                )

        extra = [
            "import builtins\nfrom graphiti_core import nodes\nbuiltins.setattr(nodes, 'x', 1)",
            "from unittest import mock\nmock.patch('graphiti_core.nodes.EntityNode')",
            ("from unittest.mock import patch as p\nfrom graphiti_core.nodes import EntityNode\n"
            "p.object(EntityNode, 'save')"),
            "import sys\nsys.modules['graphiti_core.nodes'] = None",
            "from graphiti_core.graphiti import Graphiti\nGraphiti.search = None",
        ]
        for source in extra:
            with self.subTest(source=source):
                self.assertIn("runtime-patch", self.categories(source))

    def test_dynamic_loops(self):
        source = """
        import importlib
        import sys

        MODULES = ("graphiti_core.edges", "graphiti_core.graphiti")
        for name in MODULES:
            module = importlib.import_module(name)
            module.value = 1

        for loaded in list(sys.modules.values()):
            label = getattr(loaded, "__name__", "") or ""
            if label.startswith("graphiti_core"):
                loaded.value = 1
        """
        findings = self.scan(source)
        patches = [f for f in findings if f.category == "runtime-patch"]
        imports = [f for f in findings if f.category == "internal-import"]
        self.assertEqual(len(patches), 3)
        self.assertEqual(len(imports), 1)
        self.assertIn("graphiti_core.graphiti", imports[0].detail)

    def test_public_use_and_unrelated_code_are_allowed(self):
        source = """
        from graphiti_core import Graphiti
        from graphiti_core.nodes import EntityNode
        from graphiti_core.edges import EntityEdge
        import graphiti_mcp_server
        import os

        def update(edge: EntityEdge):
            edge.invalid_at = None
            edge.entity_edges = []
            graph = Graphiti()
            graph.search("query", group_ids=["group"])

        def local_scope(EntityNode):
            EntityNode.value = 1
            setattr(EntityNode, "other", 2)

        # import graphiti_core.graphiti
        example = "import graphiti_core.graphiti"
        graphiti_mcp_server.value = 1
        os.environ["EXAMPLE"] = "1"
        getattr(os, "name")
        """
        self.assertEqual(self.scan(source), [])

    def test_invalid_configuration_fails_in_report_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.json"
            config.write_text('{"mode": "unknown"}', encoding="utf-8")
            result = self.cli(root, "--config", str(config))
            self.assertEqual(result.returncode, 2)

    def test_unparseable_file_is_reported(self):
        findings = self.scan("def broken(:\n")
        self.assertEqual([f.category for f in findings], ["scan-error"])


if __name__ == "__main__":
    unittest.main()
