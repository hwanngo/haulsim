# Decompose `simulation_generator.py` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Behavior-preservingly split the 5,466-line `backend/scripts/simulation_generator.py` into a `backend/scripts/simgen/` package behind a facade, and delete two dead modules — with no logic, signature, or output changes.

**Architecture:** Extract cohesive function groups into `simgen/*` modules in a leaf→top dependency DAG. `simulation_generator.py` becomes a facade that re-exports each module via `from backend.scripts.simgen.X import *`, keeping `process_site`/`main` and re-exporting the identical public namespace. A canonical-equivalence golden test proves behavior preservation; a namespace test proves the facade contract.

**Tech Stack:** Python 3.14, pytest/unittest, uv. No new dependencies.

## Global Constraints

- **Pure structural decomposition** — no logic/signature/output changes. The full suite must be green at EVERY commit.
- **No back-edges:** `simgen/*` modules import siblings via `from backend.scripts.simgen.X import ...` and NEVER import `simulation_generator`. Facade is a sink.
- **No module materially over ~800 lines** (cohesion may win over the number if no clean seam; document any exception in `.superpowers/sdd/progress.md`).
- Module name is `simgen/loaders.py` (NOT `io.py`).
- Public namespace preserved: `import simulation_generator as sg` and `from backend.scripts.simulation_generator import (...)` keep working unchanged.
- Test commands: `cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/ -q` (full suite, currently 71) AND the golden gate `uv run pytest tests/test_golden.py -v`.
- Golden gate uses `PYTHONHASHSEED` left UNSET (the canonicalizer neutralizes ordering); seeded site `BhpSpence`; the canonicalizer sorts ONLY empirically-unordered lists-of-dicts, never road node sequences / paths / event ledger.
- Repo root and `backend/scripts` are on `sys.path` in tests; `from backend.scripts.simgen.X import` resolves in both test and app contexts (proven: existing `from backend.core...` imports work the same way).

---

### Task 1: Delete dead modules

**Files:**
- Delete: `backend/core/routes.py`, `backend/core/tile.py`

- [ ] **Step 1: Confirm zero importers**

Run: `cd /Users/admin/Personal/MPC_Digital_Twin && grep -rIn -E "core\.(routes|tile)|from .*\b(routes|tile)\b import|import (routes|tile)\b" backend --include='*.py' | grep -v ".venv" | grep -vE "core/(routes|tile)\.py:"`
Expected: no output (the only `Tile(` use is a comment in `core/segment.py:207`).

- [ ] **Step 2: Delete and verify suite**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin
git rm backend/core/routes.py backend/core/tile.py
cd backend && uv run pytest tests/ -q
```
Expected: 71 passed.

- [ ] **Step 3: Commit**

```bash
git commit -m "chore(D): remove dead modules core/routes.py and core/tile.py (zero importers)"
```

---

### Task 2: Golden behavior-preservation harness + canonicalizer + namespace test

**Files:**
- Exists (commit it): `backend/tests/golden/generate_golden.py`
- Create: `backend/tests/golden/canonicalize.py`
- Create: `backend/tests/golden/baseline_canon.json` (generated fixture)
- Create: `backend/tests/test_golden.py`
- Create: `backend/tests/test_facade_namespace.py`

**Interfaces:**
- Produces: `canonicalize.canonicalize(obj, unordered_paths) -> obj`; `generate_golden.export_to(dir) -> dict` returning the 3 file paths.

- [ ] **Step 1: Derive the empirical sort allow-list**

Generate the baseline export TWICE on identical input and diff to find which list paths vary:
```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend
uv run python tests/golden/generate_golden.py /tmp/g1 && uv run python tests/golden/generate_golden.py /tmp/g2
python3 - <<'PY'
import json, gzip
def load(d):
    m=json.load(open(d+"/golden_model.json"))
    de=json.load(gzip.open(d+"/golden_des_inputs.json.gz"))
    return m, de
# Walk both, record dotted paths of list-of-dict fields whose element-id order differs.
# Print the differing list paths — these are the ONLY ones to canonicalize.
PY
```
Record the differing list paths (expected: machine/hauler/spec lists in model and des — e.g. `machine_list.haulers`, `haulers`, `machine_specs.hauler_specs` ordering). These become `UNORDERED_PATHS`. Do NOT include `nodes[].coords`, `roads[].nodes`, `routes[].haul/return`, or ledger.

- [ ] **Step 2: Write the canonicalizer**

`backend/tests/golden/canonicalize.py`:
```python
"""Canonicalize an export for behavior-preservation comparison.

Sorts ONLY lists-of-dicts that are empirically unordered run-to-run (UNORDERED is
the set derived from the baseline self-diff), by a total/unique key (id/machine_id,
tiebreak = full canonical JSON of the element). Never reorders road node sequences,
road paths, or the event-ledger timeline (order is semantic there)."""
import json

def _ckey(d):
    for k in ("id", "machine_id", "uid", "name"):
        if isinstance(d, dict) and k in d:
            return (str(d[k]), json.dumps(d, sort_keys=True, default=str))
    return (json.dumps(d, sort_keys=True, default=str),)

def canonicalize(obj, unordered_field_names):
    """Recursively canonicalize. unordered_field_names: set of dict KEYS whose
    list-of-dict values are unordered and may be sorted."""
    if isinstance(obj, dict):
        return {k: _canon_value(k, v, unordered_field_names) for k, v in obj.items()}
    if isinstance(obj, list):
        return [canonicalize(v, unordered_field_names) for v in obj]
    return obj

def _canon_value(key, v, unordered):
    if isinstance(v, list) and key in unordered and v and all(isinstance(e, dict) for e in v):
        return sorted((canonicalize(e, unordered) for e in v), key=_ckey)
    return canonicalize(v, unordered)

def canon_dumps(obj, unordered_field_names):
    return json.dumps(canonicalize(obj, unordered_field_names), sort_keys=True, indent=2)
```

> NOTE: the canonicalizer keys off the dict FIELD NAME holding the list (e.g.
> `"haulers"`), not a dotted path, so identically-named unordered lists are handled
> uniformly. If Step 1 shows a field name that is unordered in one place but
> order-sensitive elsewhere, switch to dotted-path matching instead — record which
> in your report.

- [ ] **Step 3: Prove canonicalizer stability across ≥3 baseline runs**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend
for i in 1 2 3; do uv run python tests/golden/generate_golden.py /tmp/gb$i; done
python3 - <<'PY'
import json, gzip, sys
sys.path.insert(0, "tests/golden")
from canonicalize import canon_dumps
UNORDERED = { ... }  # the field-name set from Step 1
def merged(d):
    m=json.load(open(d+"/golden_model.json")); de=json.load(gzip.open(d+"/golden_des_inputs.json.gz"))
    return {"model": m, "des_inputs": de}
outs=[canon_dumps(merged(f"/tmp/gb{i}"), UNORDERED) for i in (1,2,3)]
assert outs[0]==outs[1]==outs[2], "canonicalizer did NOT neutralize baseline self-noise"
open("tests/golden/baseline_canon.json","w").write(outs[0])
print("STABLE; baseline_canon.json written", len(outs[0]), "bytes")
PY
```
Expected: "STABLE". If it raises, the canonicalizer is incomplete (add the missing varying field) or over-aggressive (a sorted list was actually order-sensitive — remove it) — fix and rerun until stable. This MUST pass before proceeding.

- [ ] **Step 4: Write the golden gate test**

`backend/tests/test_golden.py`: regenerate export from current code into a temp dir, canonicalize with the SAME `UNORDERED` set, assert byte-equal to `baseline_canon.json`. Skip with a clear message ONLY if the DuckDB seed (`db/haulsim.duckdb`) is absent; otherwise it must run. Include the `UNORDERED` set as a module constant shared with Step 3 (import it from a small `tests/golden/_config.py` so Step 3 and the test use the identical set).

- [ ] **Step 5: Write the namespace test**

`backend/tests/test_facade_namespace.py`: assert `hasattr(sg, name)` for the full public list = app.py's import set `{get_connection, fetch_sites, fetch_machines, process_site, load_machine_templates, load_machines_list, load_materials, validate_material_name, DEFAULT_CONFIG, DEFAULT_MATERIAL}` PLUS every `sg.*` name referenced under `backend/tests/` (grep them; include `create_des_inputs, create_model, create_material_schedule_data, create_roads_from_trajectories, detect_zones, fetch_telemetry_data, resolve_material_density, material_catalog_key, build_material_properties, DEFAULT_MATERIAL_DENSITY, main`).

- [ ] **Step 6: Run both tests against the current monolith (must pass BEFORE any extraction)**

Run: `cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/test_golden.py tests/test_facade_namespace.py -v`
Expected: PASS (these establish the green baseline the extractions must preserve).

- [ ] **Step 7: Commit**

```bash
git add backend/tests/golden backend/tests/test_golden.py backend/tests/test_facade_namespace.py
git commit -m "test(D): canonical-equivalence golden gate + facade namespace guard (baseline green)"
```

---

### Tasks 3–12: Extract modules (one per task)

**Shared procedure for every extraction task below.** For module `X` with the listed functions:

1. Create `backend/scripts/simgen/X.py`. Add the imports it needs at the top — copy the relevant subset of the monolith's header (`import json/os/math/...`, `from typing import ...`, `import numpy as np`, etc.) plus `from backend.scripts.simgen.<dep> import <names>` for any sibling functions/constants it calls (deps are EARLIER modules only — never `simulation_generator`).
2. Move the listed function/class DEFINITIONS verbatim from `simulation_generator.py` into `X.py` (cut, not copy). Add `__all__ = [ ... ]` listing the module's public names (non-underscore + any underscore-prefixed names referenced elsewhere, e.g. `_DuckCursor`).
3. In `simulation_generator.py`, replace the removed block with `from backend.scripts.simgen.X import *` placed AFTER its dependencies' imports (maintain DAG order in the facade too).
4. If a moved function used a module-level constant, that constant must already live in `simgen/constants.py` (Task 3) or in an earlier module; import it in `X.py`.
5. Verify: `cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/ -q && uv run pytest tests/test_golden.py tests/test_facade_namespace.py -v`. ALL green (71 + golden + namespace).
6. Commit: `git commit -m "refactor(D): extract simgen/X.py (behavior-preserving)"`.

If an extraction reveals a hidden cross-dependency that would create a back-edge or an import cycle, STOP that extraction, leave those functions in the facade, and record the specific cross-dep in `.superpowers/sdd/progress.md` (per the spec's stop-condition). Report it.

---

### Task 3: `simgen/constants.py` (shared leaf) + package init

**Files:**
- Create: `backend/scripts/simgen/__init__.py` (empty)
- Create: `backend/scripts/simgen/constants.py`
- Modify: `backend/scripts/simulation_generator.py`

**Interfaces:**
- Produces: module-level constants used across layers: `DEFAULT_CONFIG`, `DEFAULT_MATERIAL`, `DEFAULT_MATERIAL_DENSITY`, `TONNES_PER_M3_TO_KG_PER_M3`, `LOADED_PAYLOAD_THRESHOLD`, `STOPPED_SPEED_THRESHOLD`, `HAULER_UID_BASE`, and any other module-level scalar constants currently defined near the top of `simulation_generator.py`. (NOT path constants that depend on `resolve_path`/`backend_dir` — those move with `loaders.py` in Task 5.)

- [ ] **Step 1:** Identify the top-of-file scalar constants. Run `grep -nE "^[A-Z_]+ = " backend/scripts/simulation_generator.py`.
- [ ] **Step 2:** Create `simgen/__init__.py` (empty) and `simgen/constants.py` with those constant definitions moved verbatim.
- [ ] **Step 3:** In `simulation_generator.py`, replace the moved constant definitions with `from backend.scripts.simgen.constants import *` (and add `__all__` to constants.py).
- [ ] **Step 4:** Verify full suite + golden + namespace green. (DEFAULT_MATERIAL_DENSITY etc. now resolve via the facade re-export.)
- [ ] **Step 5:** Commit `refactor(D): extract simgen/constants.py shared constants`.

---

### Task 4: `simgen/geometry.py`

Functions to move: `convert_coordinates`, `calculate_distance`, `douglas_peucker`, `perpendicular_distance`, `point_to_segment_distance`, `point_to_polyline_distance`, `project_point_on_polyline`, `find_contiguous_ranges`, `compute_road_bounding_box`, `bboxes_overlap`, `_remove_consecutive_duplicates`, `_compute_polyline_length`, `_compute_overlap_ratio`, `_warn_coordinate_magnitude`.
Deps: stdlib `math`, `numpy`, `typing`, `simgen.constants` (if any threshold used). Leaf otherwise.
Follow the shared procedure. Commit `refactor(D): extract simgen/geometry.py`.

---

### Task 5: `simgen/loaders.py`

Functions/constants to move: `json_bytes`, `_enc_hook`, `resolve_path`, the path constants that depend on it (`MACHINE_TEMPLATES_PATH`, `MACHINES_LIST_PATH`, `MATERIALS_PATH`, `reference_data_resolved`, `backend_dir`), `load_config`, `save_default_config`, `load_machine_templates`, `extract_machine_model`, `load_machines_list`, `load_materials`, `_material_entries`, `_find_material`, `resolve_material_density`, `validate_material_name`, `material_catalog_key`, `build_material_properties`, `get_machine_spec_from_list`, `deep_copy_dict`, `merge_dict`.
Deps: stdlib `json/os/copy`, `msgspec`, `typing`, `simgen.constants`. Note: `resolve_path`/`backend_dir` are defined here; the facade must still expose them. Keep the `from backend.core.db_config import ... REFERENCE_DATA_PATH` import that path resolution needs (in loaders.py).
Follow the shared procedure. Commit `refactor(D): extract simgen/loaders.py`.

---

### Task 6: `simgen/db.py`

Functions/classes to move: `_DuckCursor`, `_DuckConnection`, `get_connection`, `fetch_sites`, `fetch_machines`, `fetch_telemetry_data`.
Deps: `duckdb`, `typing`, `simgen.constants`, `from backend.core.db_config import DB_CONFIG, DUCKDB_PATH` (keep). `__all__` must include `_DuckCursor`, `_DuckConnection` (referenced by tests/other code if any).
Follow the shared procedure. Commit `refactor(D): extract simgen/db.py`.

---

### Task 7: `simgen/zones.py`

Functions to move: `convert_reader_zones_to_model`, `detect_zones`.
Deps: `numpy`, `shapely`/`sklearn` (DBSCAN — copy the exact imports those functions use), `simgen.geometry`, `simgen.constants`.
Follow the shared procedure. Commit `refactor(D): extract simgen/zones.py`.

---

### Task 8: `simgen/roads.py`

Functions to move: `merge_overlapping_roads`, `create_roads_from_trajectories`, `split_roads_at_intersections`, `update_routes_with_split_roads`, `find_connected_components`.
Deps: `numpy`, `collections` (deque/defaultdict), `simgen.geometry`, `simgen.constants`.
May land slightly over ~800 lines — acceptable if no clean seam; note in report.
Follow the shared procedure. Commit `refactor(D): extract simgen/roads.py`.

---

### Task 9: `simgen/routes.py`

Functions to move: `create_routes`, `get_path_entry_exit_nodes`, `update_zone_settings_for_routes`.
Deps: `collections`, `simgen.geometry`, `simgen.roads` (if it calls road helpers), `simgen.constants`.
Follow the shared procedure. Commit `refactor(D): extract simgen/routes.py`.

---

### Task 10: `simgen/specs.py`

Functions to move: `_create_default_hauler_spec`, `_create_default_loader_spec`.
Deps: `simgen.constants` only (leaf-ish). `__all__` includes both underscore names (imported by model.py and des.py).
Follow the shared procedure. Commit `refactor(D): extract simgen/specs.py`.

---

### Task 11: `simgen/operations.py`

Functions to move: `analyze_hauler_trips_from_telemetry`, `create_material_schedule_from_trips`, `create_material_schedule_data`, `create_operations_structure`, `export_route_excel`.
Deps: `openpyxl` (for excel), `simgen.geometry`, `simgen.constants`, `simgen.loaders` (deep_copy if used).
Follow the shared procedure. Commit `refactor(D): extract simgen/operations.py`.

---

### Task 12: `simgen/model.py` then `simgen/des.py`

Two commits (split this task if a reviewer would gate them separately):

12a. `simgen/model.py` — move `create_model`, `find_center_nodes_for_haulers`, `create_service_stations_for_haulers`. Deps: `simgen.{geometry,roads,routes,operations,specs,loaders,constants}`. Verify + commit `refactor(D): extract simgen/model.py`.

12b. `simgen/des.py` — move `_create_des_operations`, `create_des_inputs`. Deps: `simgen.{operations,specs,loaders,constants}` and `from backend.simulation_analysis import GPSToEventsConverter` (keep wherever the event-generation call lives; if it's inside `process_site` it stays in the facade). Verify + commit `refactor(D): extract simgen/des.py`.

After 12b, `simulation_generator.py` should contain: header imports, `from backend.scripts.simgen.* import *` (DAG order), `process_site`, `main`, and the `__main__` guard. Run `wc -l` on every `simgen/*.py` and the facade; record sizes in the report.

---

### Task 13: app.py material-validation dedup (separate no-op commit)

**Files:** Modify `backend/app.py`.

- [ ] **Step 1:** Identify the duplicated block in the export and import+export flows (`material = (config or {}).get("material") or DEFAULT_MATERIAL; if MATERIALS: validate ... -> 400`).
- [ ] **Step 2:** Extract to one helper, e.g. `_resolve_validated_material(config) -> str` that returns the canonical material or raises the project's 400 (return the same `_json({"error": ...}, 400)` the current code uses — keep behavior identical). Call it from both flows.
- [ ] **Step 3:** Verify: `cd backend && uv run pytest tests/ -q` (71) + golden + namespace green; the existing `test_export_unknown_material_returns_400` and omitted-material tests must still pass unchanged.
- [ ] **Step 4:** Commit `refactor(D): dedupe app.py material validation into one helper (no-op)`.
- [ ] If the extract is more than trivial (touches control flow, error shape), ABORT and defer to E — record in progress.md.

---

## Self-Review

**Spec coverage:** dead-code delete → Task 1 ✓; golden A1 (empirical allow-list, ≥3-run stability, committed canonical fixture) → Task 2 ✓; namespace guard → Task 2 ✓; package + constants leaf → Task 3 ✓; module map (geometry, loaders, db, zones, roads, routes, specs, operations, model, des) → Tasks 4–12 ✓; facade re-export via `import *`+`__all__`, no back-edges, DAG order → shared procedure ✓; loaders not `io` → Task 5 ✓; des<800 via specs leaf → Tasks 10/12 ✓; app.py dedup as separate no-op → Task 13 ✓; stop-condition documentation → shared procedure + Task 13 ✓; suite green per commit → every task ✓.

**Placeholder scan:** Step 1/3 of Task 2 contain `{ ... }` for the UNORDERED set — this is INTENTIONAL: the set is derived empirically at execution from the self-diff, not guessable at plan time; the steps specify exactly how to derive and where to store it (`tests/golden/_config.py`). Not a placeholder defect — it's a required runtime derivation with a concrete procedure.

**Type consistency:** `canonicalize(obj, unordered_field_names)` / `canon_dumps` signatures consistent between Task 2 steps and the golden test. Module/function names match the spec's module map. `__all__` re-export contract consistent across all extraction tasks.

**Ordering/DAG:** constants → geometry → loaders → db → zones → roads → routes → specs → operations → model → des. No module imports a later one; facade imports in the same order. No back-edges.
