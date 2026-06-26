# Sub-project D — Decompose `simulation_generator.py` + remove dead code

**Date:** 2026-06-26
**Status:** Design — approved by stakeholder proxy, pending implementation
**Part of:** AMT Cycle Workbench hardening (sequence A → **D** → B → C → E)
**Branch:** `feat/decompose-simgen` (off `main` @ post-A)

## Problem

`backend/scripts/simulation_generator.py` is a 5,466-line module mixing geometry,
IO/loaders, DB access, road/zone/route detection, model and DES-inputs assembly,
and orchestration in one namespace. It is hard to reason about and edit reliably —
a problem the next sub-project (B, multi-dump routing) makes worse, since B edits
the routing/zone core. Two confirmed-dead modules (`backend/core/routes.py`,
`backend/core/tile.py`) have zero importers.

## Goal

Behavior-preserving decomposition: delete the dead modules, and extract cohesive
units into a `backend/scripts/simgen/` package behind **unchanged public
signatures**, with `simulation_generator.py` becoming a thin **facade** that
re-exports the package so every existing import (`import simulation_generator as
sg`, `from backend.scripts.simulation_generator import ...`) keeps working
untouched. **No logic changes, no signature changes, no output changes.**

## Constraints (proxy P1 + design ruling)

- **Pure structural decomposition.** No opportunistic logic refactors. Public
  function/constant signatures unchanged. The existing test suite (71 tests) must
  be green at **every** commit.
- **No back-edges.** `simgen/*` submodules import siblings *directly*
  (`from backend.scripts.simgen.geometry import ...`) and **never** import
  `simulation_generator`. The facade is a sink.
- **Module size:** target no single new module materially over ~800 lines. If a
  clean seam doesn't exist, leave the block in the facade and **document the
  specific hidden cross-dep in `progress.md`** rather than force a contrived split.
- **Naming:** `simgen/loaders.py` (not `io.py` — avoids shadowing stdlib `io`).

## Dual-import mechanics (verified safe)

`simulation_generator.py` already does `from backend.core.db_config import ...`
and `from backend.simulation_analysis import ...`, which resolve in BOTH the test
context (top-level `import simulation_generator`; repo-root + `backend/scripts`
on `sys.path`) and the app context (`from backend.scripts.simulation_generator`).
So `from backend.scripts.simgen.X import ...` resolves identically. `backend` is
an implicit namespace package; `backend/scripts/__init__.py` exists.

## Design

### Package layout (`backend/scripts/simgen/`, with `__init__.py`)

Dependency DAG, leaf → top (each imports only from earlier layers):

| Module | Contents | ~lines |
|--------|----------|-------:|
| `geometry.py` | convert_coordinates, calculate_distance, douglas_peucker, perpendicular/segment/polyline distance, project_point_on_polyline, bbox helpers, dedup/length helpers | ~300 |
| `loaders.py` | json_bytes/_enc_hook, resolve_path, load_config/save_default_config, load_machine_templates, extract_machine_model, load_machines_list, load_materials + material helpers (resolve_material_density, validate_material_name, material_catalog_key, build_material_properties), get_machine_spec_from_list, deep_copy_dict/merge_dict | ~340 |
| `db.py` | `_DuckCursor`, `_DuckConnection`, get_connection, fetch_sites, fetch_machines, fetch_telemetry_data, _warn_coordinate_magnitude | ~230 |
| `zones.py` | convert_reader_zones_to_model, detect_zones | ~330 |
| `roads.py` | merge_overlapping_roads, create_roads_from_trajectories, split_roads_at_intersections, update_routes_with_split_roads, find_connected_components, find_contiguous_ranges | ~820* |
| `routes.py` | create_routes, get_path_entry_exit_nodes, update_zone_settings_for_routes | ~430 |
| `specs.py` | _create_default_hauler_spec, _create_default_loader_spec (shared by model + des) | ~160 |
| `operations.py` | analyze_hauler_trips_from_telemetry, create_material_schedule_from_trips, create_material_schedule_data, create_operations_structure, export_route_excel | ~560 |
| `model.py` | create_model, find_center_nodes_for_haulers, create_service_stations_for_haulers | ~640 |
| `des.py` | _create_des_operations, create_des_inputs | ~760 |

`*` `roads.py` may land slightly over ~800; if no clean seam, accept it (cohesion
> line count) and note it. `geometry.py`, `loaders.py`, `db.py` are leaves.

**Facade** (`simulation_generator.py`): keeps the module docstring, the top-level
third-party + `backend.core`/`backend.simulation_analysis` imports, module
constants that are genuinely top-level config (`DEFAULT_CONFIG`,
`DEFAULT_MATERIAL`, `DEFAULT_MATERIAL_DENSITY`, threshold constants, path
constants), and `process_site` + `main` (orchestration stays here). It ends with
`from backend.scripts.simgen.geometry import *` … one per module, each submodule
declaring `__all__`. Result: `import simulation_generator as sg` exposes the
identical public namespace; `app.py` imports unchanged.

> Constants used by submodules (e.g. `DEFAULT_MATERIAL_DENSITY`, thresholds, path
> constants) move WITH or are imported BY the submodule that needs them, to avoid
> back-edges. Where a constant is needed by multiple layers, it lives in the
> lowest layer that needs it (e.g. `loaders.py` or a tiny `constants` block) and
> the facade re-exports it. The facade must still expose every constant currently
> accessible as `sg.NAME`.

### Dead-code removal

Delete `backend/core/routes.py` and `backend/core/tile.py` (zero importers; the
only `Tile(` reference is a commented-out line in `core/segment.py:207`). Separate
commit, first.

### app.py validation dedup (separate, labeled commit)

The material-validation block is duplicated in app.py's export and import+export
flows (carry-forward from A). Extract to one helper (e.g.
`_resolve_validated_material(config) -> str`). **Pure behavioral no-op**: identical
400, identical valid-names list. Its own commit so the audit can isolate it. If it
proves more than a trivial extract, defer to E instead.

## Acceptance test — A1 canonical-equivalence golden (binding)

The unit suite is necessary but not sufficient (A proved green units can hide a
broken integration path). The binding behavior-preservation proof:

1. **Harness:** `backend/tests/golden/generate_golden.py` runs `process_site` on
   seeded site `BhpSpence` with a fixed config → `model.json`,
   `des_inputs.json.gz`, `ledger.json.gz`. (Already written; deterministic config,
   `random_seed` fixed.)
2. **Empirical sort allow-list:** run the baseline export **twice** on identical
   input and diff. The set of list paths that vary = the unordered lists to
   canonicalize. Sort **those and only those**; never sort road node sequences,
   road paths/geometry, or the event-ledger timeline (order is semantic; ledger is
   already byte-stable).
3. **Canonicalizer:** sorts the empirically-unordered lists-of-dicts by a
   total/unique key (`id`/`machine_id`; tiebreak = full canonical JSON of the
   element), recurses, and `json.dumps(..., sort_keys=True)`. A genuine drop/dup/
   value/inner-sequence regression still changes the canonical output → fails.
4. **Prove the canonicalizer:** run the baseline **≥3 times**, canonicalize each,
   assert all three canonical outputs are byte-identical. Only then is the gate
   valid. Commit the canonicalized golden as the fixture
   (`backend/tests/golden/baseline_canon.json`).
5. **Gate:** a pytest test (`test_golden_behavior_preserved`) regenerates the
   export from current code, canonicalizes, and asserts byte-equality with the
   committed canonical golden. Spot-check after the highest-risk extractions
   (operations, model, des) and run at the end.

### Namespace-completeness test

`test_facade_namespace` asserts `hasattr(sg, name)` for the full known public list:
app.py's import set + the `sg.*` names referenced across `backend/tests/`. Makes
the re-export contract explicit rather than implicit-in-coverage.

## Execution order (phased, leaf-first; one commit each, suite green after each)

1. Delete dead modules (`routes.py`, `tile.py`).
2. Capture + prove the canonical golden; add `test_golden_behavior_preserved` +
   `test_facade_namespace` (RED→GREEN against current monolith — they must pass
   before any extraction, establishing the baseline).
3. Extract `geometry.py`. 4. `loaders.py`. 5. `db.py`. 6. `zones.py`.
7. `roads.py`. 8. `routes.py`. 9. `specs.py`. 10. `operations.py`.
11. `model.py`. 12. `des.py`.
13. app.py validation dedup (separate commit).
Each extraction: move code, add facade `from … import *`, run FULL suite **and**
the golden gate; commit only when green.

## Testing

- Existing 71 tests green at every commit (regression guard).
- New: `test_golden_behavior_preserved` (canonical-equivalence), `test_facade_namespace`.
- The golden harness + canonical fixture committed under `backend/tests/golden/`.

## Out of scope (deferred)

- Deterministic output ordering (the real fix for the baseline self-noise) → **E**
  (E-1). B must not depend on it.
- Any logic/behavior/signature change. Any new feature.
- Splitting `process_site`/`main` out of the facade (orchestration stays).

## Definition of done

Dead modules deleted; `simgen/` package created with the module map above behind
unchanged signatures and no back-edges; facade re-exports the identical public
namespace (`test_facade_namespace` green); app.py validation dedup landed as a
no-op; **`post-D-canon == baseline-canon`** with the canonicalizer proven stable
over ≥3 baseline runs; full suite green at every commit; any entangled block left
in the facade is documented in `progress.md`; whole-branch adversarial review +
proxy audit pass.
