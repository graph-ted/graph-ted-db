# Graphiti public API guard (REQ-230)

Only Graphiti's documented public API may be used, including for read-only access.
This check scans Python files (`.py` and `.pyi`) with an abstract syntax tree.
It does not import Graphiti or the scanned code, and it needs only the Python standard library.

```bash
python scripts/check_graphiti_api.py
python scripts/check_graphiti_api.py --enforce
python scripts/check_graphiti_api.py --json
python -m pytest -q tests/test_graphiti_api_guard.py
```

## Modes

The default mode is recorded in `scripts/graphiti_api_allowlist.json`.
It is currently `report`: findings are printed and added to the GitHub job summary,
and the command exits with status 0. `--enforce`, `--mode enforce`, or setting
`"mode": "enforce"` in that file makes the command exit with status 1 when there are findings.
Switch the configured mode to `enforce` after the runtime patches are retired (REQ-229).
An invalid configuration always exits with status 2.

The check runs in the existing GitHub-hosted Linux test job. Both repositories that import
Graphiti, graph-ted-engine and graph-ted-db, carry the same guard; update both together.

## What is reported

- `internal-import`: an `import` or `from ... import` of a Graphiti
  module outside the allowlist, including aliases and submodules imported from a parent package.
  Also detected are static module names passed to `importlib.import_module`,
  `__import__` or `sys.modules`, and access to a known internal submodule
  through an imported parent.
- `runtime-patch`: assigning to or deleting attributes or items of Graphiti modules,
  classes or functions; `setattr` and `delattr`; mutations of Graphiti
  containers; changes to `sys.modules`; and patches made with pytest
  `monkeypatch` or `unittest.mock`.
- `reflection`: `getattr` on a Graphiti module.
- `scan-error`: a Python file that cannot be read or parsed.

Tests are scanned and counted separately in the summary, because test patches also change
Graphiti. Setting data fields on an instance, such as `edge.invalid_at = ...` on an
edge returned by a public read, is allowed.

This is a static check within each file. It follows imports, simple aliases and loops over
literal collections. It cannot resolve module names computed entirely at runtime, modules
passed between functions or files, or code embedded in strings. A loop over several possible
modules can produce one finding for each possible module.

## Allowlist

The allowlist is the top-level `graphiti_core` package plus the modules imported in
examples in the upstream [README for v1.0.1](https://github.com/getzep/graphiti/blob/v1.0.1/README.md)
and upstream documentation: the tagged
[MIGRATION.md](https://github.com/getzep/graphiti/blob/v1.0.1/MIGRATION.md),
[OTEL_TRACING.md](https://github.com/getzep/graphiti/blob/v1.0.1/OTEL_TRACING.md), and the
[Graphiti documentation](https://help.getzep.com/graphiti), read on 2027-01-01.
The basis is graphiti-core 1.0.1, the target version of REQ-228. Existing imports are checked against that target version.

Only exact modules are allowed; a child module of an allowed package is not allowed unless it
is listed itself. Modules mentioned only in prose or used only in the upstream
`examples/` directory are not included. The website documentation is not tagged to a
package release, so a module shown there must also exist in the tagged release.
`graphiti_core.llm_client.groq_client`, for example, appears in the website docs but
was removed in 1.0.1 and is excluded.

| Module | Upstream example |
|---|---|
| `graphiti_core` | [v1.0.1 README.md line 236](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L236) |
| `graphiti_core.cross_encoder` (`CrossEncoderClient`, package level only) | [v1.0.1 cross_encoder/__init__.py](https://github.com/getzep/graphiti/blob/v1.0.1/graphiti_core/cross_encoder/__init__.py): package `__all__` exports the abstract client base meant to be implemented |
| `graphiti_core.cross_encoder.gemini_reranker_client` | [v1.0.1 README.md line 524](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L524) |
| `graphiti_core.cross_encoder.openai_reranker_client` | [v1.0.1 README.md line 584](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L584) |
| `graphiti_core.driver.falkordb_driver` | [v1.0.1 README.md line 407](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L407) |
| `graphiti_core.driver.neo4j_driver` | [v1.0.1 README.md line 389](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L389) |
| `graphiti_core.driver.neptune_driver` | [v1.0.1 README.md line 431](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L431) |
| `graphiti_core.driver.relate_driver` | [v1.0.1 README.md line 237](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L237) |
| `graphiti_core.edges` | [v1.0.1 MIGRATION.md line 379](https://github.com/getzep/graphiti/blob/v1.0.1/MIGRATION.md#L379) |
| `graphiti_core.embedder` (`EmbedderClient`, package level only) | [v1.0.1 embedder/__init__.py](https://github.com/getzep/graphiti/blob/v1.0.1/graphiti_core/embedder/__init__.py): package `__all__` exports the abstract client base meant to be implemented |
| `graphiti_core.embedder.azure_openai` | [v1.0.1 README.md line 460](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L460) |
| `graphiti_core.embedder.gemini` | [v1.0.1 README.md line 523](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L523) |
| `graphiti_core.embedder.openai` | [v1.0.1 README.md line 583](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L583) |
| `graphiti_core.ingestion` | [v1.0.1 README.md line 879](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L879) |
| `graphiti_core.llm_client` | [v1.0.1 README.md line 456](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L456) |
| `graphiti_core.llm_client.anthropic_client` | [v1.0.1 README.md line 733](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L733) |
| `graphiti_core.llm_client.azure_openai_client` | [v1.0.1 README.md line 458](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L458) |
| `graphiti_core.llm_client.config` | [v1.0.1 README.md line 459](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L459) |
| `graphiti_core.llm_client.gemini_client` | [v1.0.1 README.md line 522](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L522) |
| `graphiti_core.llm_client.openai_generic_client` | [v1.0.1 README.md line 582](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L582) |
| `graphiti_core.nodes` | [v1.0.1 README.md line 653](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L653) |
| `graphiti_core.prompts` | [v1.0.1 README.md line 745](https://github.com/getzep/graphiti/blob/v1.0.1/README.md#L745) |
| `graphiti_core.search.search_config_recipes` | [v1.0.1 MIGRATION.md line 280](https://github.com/getzep/graphiti/blob/v1.0.1/MIGRATION.md#L280) |
| `graphiti_core.search.search_filters` | [Graphiti docs: core-concepts/custom-entity-and-edge-types.md](https://help.getzep.com/v4/graphiti/core-concepts/custom-entity-and-edge-types.md) |
| `graphiti_core.utils.bulk_utils` | [Graphiti docs: integrations/lang-graph-agent.md](https://help.getzep.com/v4/graphiti/integrations/lang-graph-agent.md) |
| `graphiti_core.utils.maintenance.graph_data_operations` | [Graphiti docs: integrations/lang-graph-agent.md](https://help.getzep.com/v4/graphiti/integrations/lang-graph-agent.md) |

### Driver extension interface (REQ-230)

The driver-extension interface is also public. Source: getzep/graphiti `spec/driver-operations-redesign.md` at tag v1.0.1, [line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7): "adding a new DB backend is as simple as implementing a driver with the operations interfaces filled out".

The 11 allowed submodules of `graphiti_core.driver.operations` define exactly the 11 ABCs in `__all__` of [the v1.0.1 package](https://github.com/getzep/graphiti/blob/v1.0.1/graphiti_core/driver/operations/__init__.py).

`graphiti_core.driver.query_executor` defines `QueryExecutor` and `Transaction`, which the operations ABCs use ([v1.0.1 spec, lines 66-74](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L66-L74), [line 107](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L107)).

| Module | Upstream source |
|---|---|
| `graphiti_core.driver.driver` (`GraphDriver`) | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.community_edge_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.community_node_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.entity_edge_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.entity_node_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.episode_node_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.episodic_edge_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.graph_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.has_episode_edge_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.next_episode_edge_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.saga_node_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.operations.search_ops` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |
| `graphiti_core.driver.query_executor` (`QueryExecutor`, `Transaction`) | [v1.0.1 spec/driver-operations-redesign.md line 74](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L74) |
| `graphiti_core.errors` | [v1.0.1 spec/driver-operations-redesign.md line 7](https://github.com/getzep/graphiti/blob/v1.0.1/spec/driver-operations-redesign.md#L7) |

The helper modules `graphiti_core.driver.operations.episodic_edge_ops_base`, `graphiti_core.driver.operations.graph_utils`, `graphiti_core.driver.operations.query_runner` and `graphiti_core.driver.operations.simple_edge_ops` are not allowed.

Vendor-specific `graphiti_core.driver.neo4j.operations.*` and `graphiti_core.driver.falkordb.operations.*` modules are not allowed.

The `known_modules` list in the JSON file enumerates the modules shipped in
graphiti-core `1.0.1`. It only lets the scanner distinguish a
submodule from a class or function; being listed there does not make a module allowed.

## Updating the allowlist for an upgrade

1. Identify the new graphiti-core release and review the
   [upgrade process](../docs/upgrading.md).
2. Read that release's tagged README and other documentation in
   [getzep/graphiti](https://github.com/getzep/graphiti), and the
   [official Graphiti docs](https://help.getzep.com/graphiti). Extract the module imports
   from their code examples.
3. Update `allowed_modules`, keeping `graphiti_core` and adding only modules
   that exist in the new release. Record a link to an upstream example for each module.
   Remove modules that are no longer documented.
4. Refresh `known_modules` from the files in that release's
   `graphiti_core` package (without importing it), and set
   `graphiti_core_version`.
5. Update the table above and make the same allowlist changes in the other repository.
6. Run the scanner and its tests, and review the findings in the same pull request as the
   upgrade.
