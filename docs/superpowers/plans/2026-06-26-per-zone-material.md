# Per-Load-Zone Material Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let each detected load zone carry its own material (operator-assigned), producing a multi-entry `material_properties` catalog with coherent per-zone references, while a no-assignment export stays byte-identical to today.

**Architecture:** A new pure resolver in `loaders.py` turns `(detected load zones, zone_materials map, site default, materials.json)` into: a multi-entry catalog (ids 1..N sorted by material name), a `zone_id → catalog_key` map (for DES load-zone refs), a `zone_name → (material, density)` map (for schedule entries), and a list of unmatched-key warnings. Every downstream builder (`create_model`, `create_des_inputs`, the two schedule builders) gains optional params that, when `None`, reproduce today's single-material behaviour exactly. `process_site` calls the resolver once and threads the results through. `app.py` validates each `zone_materials` *value* (unknown → 400) but not its keys (zones aren't known until detection runs), and enriches the export-complete payload with the detected load zones so the frontend can offer per-zone dropdowns on the next refine-and-re-export.

**Tech Stack:** Python 3.14, Litestar, DuckDB, Polars/NumPy, pytest, uv (backend); React 19 + TypeScript (strict) + Chakra UI v3, Zod, Vitest + RTL, pnpm (frontend).

## Global Constraints

- Branch: `feat/per-zone-material` — already checked out off `main`. Do NOT switch branches.
- Working directory root: `/Users/admin/Personal/MPC_Digital_Twin`; backend `…/backend`, frontend `…/frontend`.
- **Backward-compat (load-bearing):** no `zone_materials` (or `None`/empty) → **exactly today's output**. The existing golden (`backend/tests/golden/baseline.json`) must stay **byte-identical**. Run `uv run pytest tests/test_golden.py tests/test_determinism.py -q` after every backend task.
- **Determinism:** preserve every existing `sorted(...)` / `ORDER BY` anchor. New catalog ids are assigned by **sorted material name**. Multi-material output must be byte-identical across ≥3 runs.
- **Catalog key:** `material_catalog_key(name, density)` = `f"{name}_{int(density)}"` (already exists, `loaders.py:334`). Density (kg/m³) = `loose_density_tpm3 × 1000` (`TONNES_PER_M3_TO_KG_PER_M3`, `constants.py:77`).
- **Two distinct failure modes:** an unknown material **value** in `zone_materials` → **HTTP 400 fail-fast** before the job starts, listing valid names. An unmatched **key** (a `load_zone_id` not detected in the current export) → **logged warning + site-wide default**, job still succeeds. Never the reverse, never silent-drop of an unmatched key without a warning.
- **Scope fence:** per-LOAD-zone only. Does NOT fix E-3 (schedule-collapse stays `xfail`). No per-truck tonnage. After the work, re-confirm `tests/test_routing.py::TestRouteScheduleCoherence` still trips for its documented cause.
- **Frontend:** the per-zone UI task MUST be designed and built with the **ui-ux-pro-max** skill. All TypeScript passes `cd frontend && pnpm typecheck`; Vitest via `pnpm test`.
- Backend test target: currently **142 passed + 1 xfailed**; each task adds tests on top.
- Spec: `docs/superpowers/specs/2026-06-26-per-zone-material-design.md` (binding rulings).
- Report file: `.superpowers/sdd/task-g-report.md`.

---

## File Structure

**Created:**
- `backend/tests/test_zone_materials.py` — unit tests for the resolver + per-zone coherence + edge cases (Tasks 1–5, 7).
- `backend/tests/golden/baseline_multi_material.json` — new multi-material golden fixture (Task 7).

**Modified:**
- `backend/scripts/simgen/loaders.py` — add `resolve_zone_material_assignment(...)` and `build_material_catalog(...)`; keep `build_material_properties` as a thin single-material wrapper (Task 1).
- `backend/scripts/simgen/des.py` — `create_des_inputs` + `_create_des_operations` accept resolved catalog / `zone_id→key` / `zone_name→(mat,density)` (Task 2).
- `backend/scripts/simgen/operations.py` — `create_material_schedule_from_trips`, `create_material_schedule_data`, `create_operations_structure` accept an optional `zone_material_map` (Task 3).
- `backend/scripts/simgen/model.py` — `create_model` threads `zone_material_map` into `create_operations_structure` (Task 4).
- `backend/scripts/simulation_generator.py` — `process_site` accepts `zone_materials`, calls the resolver, threads results, prints warnings (Task 5).
- `backend/app.py` — accept + value-validate `zone_materials`; thread to `process_site`; enrich export-complete event + `ExportFiles` with detected `load_zones` (Task 6).
- `backend/tests/golden/generate_golden.py` — add a multi-material generator entry point (Task 7).
- `frontend/src/types.ts` — `zone_materials` in `exportConfigSchema`; `load_zones` in `exportEventSchema`/`ExportFiles` (Task 8).
- `frontend/src/components/ExportPanel.tsx` — per-zone material UI (Task 9).
- `frontend/src/components/__tests__/ExportPanel.test.tsx` — per-zone Vitest tests (Task 9).

---

### Task 1: Material resolver + multi-entry catalog (loaders.py)

**Files:**
- Modify: `backend/scripts/simgen/loaders.py:339-343` (generalize the catalog builder) + add two new functions after `build_material_properties`.
- Test: `backend/tests/test_zone_materials.py` (create).

**Interfaces:**
- Consumes: `material_catalog_key(name, density)` (`loaders.py:334`), `resolve_material_density(name, materials)` (`loaders.py:300`), `_material_entries` (`loaders.py:283`).
- Produces:
  - `build_material_catalog(materials_with_density: list[tuple[str, float]]) -> dict[str, dict]` — multi-entry catalog, ids 1..N by **sorted material name**, key `material_catalog_key(name, density)`, value `{"id": i, "material": name, "density": density}`. A single material yields the same shape as today (`{key: {"id": 1, "material": name, "density": density}}`).
  - `resolve_zone_material_assignment(load_zones, zone_materials, site_material, materials) -> ZoneMaterialResolution` where `ZoneMaterialResolution` is a `namedtuple` with fields `catalog` (dict), `zone_id_to_key` (dict[int,str]), `zone_name_to_md` (dict[str, tuple[str, float]]), `warnings` (list[str]).

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_zone_materials.py`:

```python
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from scripts.simgen.loaders import (  # noqa: E402
    build_material_catalog,
    build_material_properties,
    resolve_zone_material_assignment,
    material_catalog_key,
)

# A minimal in-memory materials.json stand-in (loose_density_tpm3 in t/m³).
MATERIALS = {
    "materials": [
        {"name": "copper_ore", "display_name": "Copper ore", "loose_density_tpm3": 1.6},
        {"name": "iron_ore", "display_name": "Iron ore", "loose_density_tpm3": 2.1},
        {"name": "coal", "display_name": "Coal", "loose_density_tpm3": 0.9},
    ]
}


class TestBuildMaterialCatalog(unittest.TestCase):
    def test_single_material_is_id_1_byte_identical_to_legacy(self):
        # The backward-compat linchpin: one material -> exactly the legacy shape.
        cat = build_material_catalog([("copper_ore", 1600.0)])
        self.assertEqual(cat, {"copper_ore_1600": {"id": 1, "material": "copper_ore", "density": 1600.0}})
        self.assertEqual(cat, build_material_properties("copper_ore", 1600.0))

    def test_two_materials_ids_sorted_by_name(self):
        # coal < copper_ore alphabetically -> coal gets id 1.
        cat = build_material_catalog([("copper_ore", 1600.0), ("coal", 900.0)])
        self.assertEqual(cat["coal_900"]["id"], 1)
        self.assertEqual(cat["copper_ore_1600"]["id"], 2)

    def test_duplicate_material_collapses_to_one_entry(self):
        cat = build_material_catalog([("copper_ore", 1600.0), ("copper_ore", 1600.0)])
        self.assertEqual(len(cat), 1)
        self.assertEqual(cat["copper_ore_1600"]["id"], 1)


class TestResolveZoneMaterialAssignment(unittest.TestCase):
    def _zones(self):
        return [{"id": 1, "name": "Load zone 1"}, {"id": 2, "name": "Load zone 2"}]

    def test_no_map_all_zones_use_site_default(self):
        r = resolve_zone_material_assignment(self._zones(), None, "copper_ore", MATERIALS)
        self.assertEqual(r.catalog, {"copper_ore_1600": {"id": 1, "material": "copper_ore", "density": 1600.0}})
        self.assertEqual(r.zone_id_to_key, {1: "copper_ore_1600", 2: "copper_ore_1600"})
        self.assertEqual(r.zone_name_to_md, {"Load zone 1": ("copper_ore", 1600.0),
                                             "Load zone 2": ("copper_ore", 1600.0)})
        self.assertEqual(r.warnings, [])

    def test_per_zone_assignment_builds_multi_catalog(self):
        r = resolve_zone_material_assignment(self._zones(), {2: "iron_ore"}, "copper_ore", MATERIALS)
        self.assertEqual(r.zone_id_to_key, {1: "copper_ore_1600", 2: "iron_ore_2100"})
        self.assertEqual(r.zone_name_to_md["Load zone 2"], ("iron_ore", 2100.0))
        # catalog = exactly the distinct assigned materials, ids sorted by name
        self.assertEqual(set(r.catalog), {"copper_ore_1600", "iron_ore_2100"})
        self.assertEqual(r.catalog["copper_ore_1600"]["id"], 1)
        self.assertEqual(r.catalog["iron_ore_2100"]["id"], 2)

    def test_all_default_map_collapses_to_single_entry(self):
        # Map present but every value == site default -> identical to no-map path.
        r_map = resolve_zone_material_assignment(self._zones(), {1: "copper_ore", 2: "copper_ore"},
                                                 "copper_ore", MATERIALS)
        r_none = resolve_zone_material_assignment(self._zones(), None, "copper_ore", MATERIALS)
        self.assertEqual(r_map.catalog, r_none.catalog)
        self.assertEqual(r_map.zone_id_to_key, r_none.zone_id_to_key)
        self.assertEqual(len(r_map.catalog), 1)

    def test_unmatched_key_warns_and_falls_back_to_default(self):
        # Zone id 99 not detected -> warning, no effect on output, job proceeds.
        r = resolve_zone_material_assignment(self._zones(), {99: "iron_ore"}, "copper_ore", MATERIALS)
        self.assertEqual(set(r.catalog), {"copper_ore_1600"})
        self.assertEqual(r.zone_id_to_key, {1: "copper_ore_1600", 2: "copper_ore_1600"})
        self.assertTrue(any("99" in w for w in r.warnings))

    def test_catalog_is_exactly_distinct_assigned(self):
        # iron_ore assigned to both zones -> only iron_ore in catalog, no orphan default.
        r = resolve_zone_material_assignment(self._zones(), {1: "iron_ore", 2: "iron_ore"},
                                             "copper_ore", MATERIALS)
        self.assertEqual(set(r.catalog), {"iron_ore_2100"})


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_zone_materials.py -q`
Expected: ImportError / failures — `build_material_catalog` and `resolve_zone_material_assignment` don't exist yet.

- [ ] **Step 3: Implement the resolver in loaders.py**

In `backend/scripts/simgen/loaders.py`, replace the single-material `build_material_properties` (lines 339-343) with a multi-material catalog builder plus a backward-compat wrapper, and add the resolver. Also add `from collections import namedtuple` and `from typing import List, Tuple` if not already imported (the file already imports `Dict, Optional, Any, List` — verify; add `Tuple` to the typing import).

Replace lines 339-343:

```python
def build_material_catalog(materials_with_density: "List[Tuple[str, float]]") -> Dict[str, Dict]:
    """Multi-entry des_inputs material_properties catalog.

    `materials_with_density` is a list of (name, density_kg_m3) pairs (duplicates
    allowed; they collapse). Ids are assigned 1..N by SORTED material name so the
    output is deterministic (D-0) and a single material always gets id 1 — keeping
    the default path byte-identical to the pre-multi-material behaviour.
    """
    # Distinct (name, density) by name; a name maps to one density here (the
    # resolver guarantees one density per material).
    by_name: Dict[str, float] = {}
    for name, density in materials_with_density:
        by_name[name] = density
    catalog: Dict[str, Dict] = {}
    for idx, name in enumerate(sorted(by_name), start=1):
        density = by_name[name]
        catalog[material_catalog_key(name, density)] = {
            "id": idx, "material": name, "density": density,
        }
    return catalog


def build_material_properties(name: str, density: float) -> Dict[str, Dict]:
    """Single-material des_inputs material_properties catalog (back-compat wrapper)."""
    return build_material_catalog([(name, density)])


ZoneMaterialResolution = namedtuple(
    "ZoneMaterialResolution",
    ["catalog", "zone_id_to_key", "zone_name_to_md", "warnings"],
)


def resolve_zone_material_assignment(
    load_zones: "List[Dict]",
    zone_materials: "Optional[Dict[int, str]]",
    site_material: str,
    materials: "Optional[Dict[str, Any]]",
) -> "ZoneMaterialResolution":
    """Resolve each detected load zone to a material and build the catalog.

    - `load_zones`: detected load zones (each has "id" and "name").
    - `zone_materials`: optional {load_zone_id: material_name}; values are assumed
      already validated as known names (app.py validates before the job starts).
      Keys are matched against detected zone ids here.
    - `site_material`: the universal default for any unmapped zone.
    - `materials`: parsed materials.json (for density lookup).

    Returns ZoneMaterialResolution(catalog, zone_id_to_key, zone_name_to_md, warnings).
    An unmatched zone_materials key (a zone id not in `load_zones`) produces a
    warning string and is otherwise ignored (the export still succeeds).
    """
    zm = {int(k): v for k, v in (zone_materials or {}).items()}
    detected_ids = {z["id"] for z in load_zones}

    warnings: List[str] = []
    for zid in sorted(zm):
        if zid not in detected_ids:
            warnings.append(
                f"zone_materials key {zid} does not match any detected load zone; "
                f"using site default '{site_material}' for all unmapped zones"
            )

    # Per-zone material name (mapped value if the zone is mapped, else site default).
    zone_id_to_material: Dict[int, str] = {}
    density_cache: Dict[str, float] = {}
    for zone in load_zones:
        zid = zone["id"]
        mat = zm.get(zid, site_material)
        zone_id_to_material[zid] = mat
        if mat not in density_cache:
            density_cache[mat] = resolve_material_density(mat, materials)

    catalog = build_material_catalog(
        [(mat, density_cache[mat]) for mat in zone_id_to_material.values()]
    )

    zone_id_to_key: Dict[int, str] = {
        zid: material_catalog_key(mat, density_cache[mat])
        for zid, mat in zone_id_to_material.items()
    }
    zone_name_to_md: Dict[str, "Tuple[str, float]"] = {
        zone["name"]: (zone_id_to_material[zone["id"]], density_cache[zone_id_to_material[zone["id"]]])
        for zone in load_zones
    }
    return ZoneMaterialResolution(catalog, zone_id_to_key, zone_name_to_md, warnings)
```

Add `namedtuple` import at the top of the file (with the other stdlib imports):

```python
from collections import namedtuple
```

And ensure `Tuple` is in the `typing` import line (e.g. `from typing import Dict, List, Optional, Any, Tuple`).

Add the three new public names to the module `__all__` if `loaders.py` defines one (it lists `build_material_properties` at line 42 — add `build_material_catalog`, `resolve_zone_material_assignment`, `ZoneMaterialResolution` next to it).

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd backend && uv run pytest tests/test_zone_materials.py -q`
Expected: all tests pass.

- [ ] **Step 5: Golden gate (no behaviour change yet for the default path)**

Run: `cd backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q`
Expected: byte-identical pass (`build_material_properties` still returns the same single-entry shape).

- [ ] **Step 6: Commit**

```bash
git add backend/scripts/simgen/loaders.py backend/tests/test_zone_materials.py
git commit -m "feat(G): material resolver + multi-entry catalog (loaders)"
```

---

### Task 2: Thread resolved catalog + per-zone refs through DES (des.py)

**Files:**
- Modify: `backend/scripts/simgen/des.py` — `create_des_inputs` (signature ~141-152, catalog at ~181/763, load-zone ref at ~194) and `_create_des_operations` (signature ~20-33, schedule call ~63-72, call site ~871-881).
- Test: `backend/tests/test_zone_materials.py` (append).

**Interfaces:**
- Consumes: `resolve_zone_material_assignment` (Task 1); `create_material_schedule_from_trips` (Task 3 adds `zone_material_map`).
- Produces: `create_des_inputs(..., material_catalog=None, zone_id_to_key=None, zone_material_map=None)`. When all three are `None`, behaviour is unchanged (single material from `material`/`density`). When provided: `material_properties` = `material_catalog`; each DES load zone's `material` ref = `[zone_id_to_key[zone_id]]`; the schedule receives `zone_material_map`.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_zone_materials.py`:

```python
class TestDesPerZoneRefs(unittest.TestCase):
    def test_create_des_inputs_uses_resolved_catalog_and_per_zone_refs(self):
        from scripts.simgen.des import create_des_inputs
        from scripts.simgen.loaders import resolve_zone_material_assignment

        model = {
            "nodes": [], "roads": [],
            "load_zones": [{"id": 1, "name": "Load zone 1"}, {"id": 2, "name": "Load zone 2"}],
            "dump_zones": [{"id": 1, "name": "Dump zone 1"}],
            "routes": [],
        }
        res = resolve_zone_material_assignment(
            model["load_zones"], {2: "iron_ore"}, "copper_ore", MATERIALS
        )
        des = create_des_inputs(
            model, {}, "TestSite", sim_time=480,
            material="copper_ore", density=1600.0,
            material_catalog=res.catalog,
            zone_id_to_key=res.zone_id_to_key,
            zone_material_map=res.zone_name_to_md,
        )
        self.assertEqual(set(des["material_properties"]), {"copper_ore_1600", "iron_ore_2100"})
        lz = {z["id"]: z for z in des["load_zones"]}
        self.assertEqual(lz[1]["material"], ["copper_ore_1600"])
        self.assertEqual(lz[2]["material"], ["iron_ore_2100"])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_zone_materials.py::TestDesPerZoneRefs -q`
Expected: FAIL — `create_des_inputs` has no `material_catalog`/`zone_id_to_key`/`zone_material_map` kwargs.

- [ ] **Step 3: Implement the threading in des.py**

(a) Extend the `create_des_inputs` signature (after `density: Optional[float] = None,` at line 151):

```python
    material_catalog: Optional[Dict[str, Dict]] = None,
    zone_id_to_key: Optional[Dict[int, str]] = None,
    zone_material_map: Optional[Dict[str, "Tuple[str, float]"]] = None,
```

(b) Replace the single-key load-zone construction (lines 189-200) so each zone uses its resolved key when available, else the legacy single key:

```python
    # Convert zones to DES format
    des_load_zones = []
    for zone in load_zones:
        zone_key = zone_id_to_key.get(zone["id"], _catalog_key) if zone_id_to_key else _catalog_key
        des_zone = {
            "id": zone["id"],
            "name": zone["name"],
            "material": [zone_key],
            "terminal_zone": False,
        }
        des_load_zones.append(des_zone)
```

(c) Replace the catalog line (763) so a resolved catalog wins:

```python
        "material_properties": material_catalog if material_catalog is not None else build_material_properties(material, density),
```

(d) Pass `zone_material_map` into `_create_des_operations` (call site at lines 871-881) — add `zone_material_map=zone_material_map,` to the kwargs.

(e) Extend `_create_des_operations` signature (after `density: float = DEFAULT_MATERIAL_DENSITY,` at line 32):

```python
    zone_material_map: Optional[Dict[str, "Tuple[str, float]"]] = None,
```

and pass it into the `create_material_schedule_from_trips(...)` call (lines 63-72) by adding `zone_material_map=zone_material_map,`.

(f) Ensure `Tuple` is imported in des.py's typing import.

- [ ] **Step 4: Run the new test + golden gate**

Run: `cd backend && uv run pytest tests/test_zone_materials.py -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q`
Expected: new test passes; golden byte-identical (all new params default `None` on the existing call path).

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simgen/des.py backend/tests/test_zone_materials.py
git commit -m "feat(G): thread resolved catalog + per-zone refs through DES"
```

---

### Task 3: Per-zone material in the schedule builders (operations.py)

**Files:**
- Modify: `backend/scripts/simgen/operations.py` — `create_material_schedule_from_trips` (signature ~213-222, item dict ~315-327), `create_material_schedule_data` (signature ~333+, item dict), `create_operations_structure` (signature ~444+, schedule-data call).
- Test: `backend/tests/test_zone_materials.py` (append).

**Interfaces:**
- Consumes: nothing new.
- Produces: each of the three functions gains `zone_material_map: Optional[Dict[str, Tuple[str, float]]] = None`. When set, each emitted schedule item's `material`/`density` is looked up by its `load_zone` name from `zone_material_map`, falling back to `default_material`/`default_density` for an unmapped name. When `None`, behaviour is unchanged.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_zone_materials.py`:

```python
class TestSchedulePerZone(unittest.TestCase):
    def test_schedule_entry_carries_its_zone_material(self):
        from scripts.simgen.operations import create_material_schedule_from_trips

        trips_by_machine = {
            10: [{"load_zone_name": "Load zone 1", "dump_zone_name": "Dump zone 1"}],
            20: [{"load_zone_name": "Load zone 2", "dump_zone_name": "Dump zone 1"}],
        }
        zmap = {"Load zone 1": ("copper_ore", 1600.0), "Load zone 2": ("iron_ore", 2100.0)}
        data = create_material_schedule_from_trips(
            trips_by_machine,
            machine_id_to_hauler_group={10: 1, 20: 2},
            default_material="copper_ore", default_density=1600.0,
            zone_material_map=zmap,
        )
        by_lz = {d["load_zone"]: d for d in data}
        self.assertEqual((by_lz["Load zone 1"]["material"], by_lz["Load zone 1"]["density"]), ("copper_ore", 1600.0))
        self.assertEqual((by_lz["Load zone 2"]["material"], by_lz["Load zone 2"]["density"]), ("iron_ore", 2100.0))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_zone_materials.py::TestSchedulePerZone -q`
Expected: FAIL — no `zone_material_map` kwarg.

- [ ] **Step 3: Implement in operations.py**

Add a small local helper near the top of `operations.py` (module level, after the imports):

```python
def _resolve_item_material(lz_name, zone_material_map, default_material, default_density):
    """Per-zone (material, density) for a schedule item, falling back to the default."""
    if zone_material_map and lz_name in zone_material_map:
        return zone_material_map[lz_name]
    return default_material, default_density
```

In `create_material_schedule_from_trips`:
- Add `zone_material_map: Optional[Dict[str, "Tuple[str, float]"]] = None,` to the signature (after `default_material`).
- Replace the item's material/density (lines 321-322) with:

```python
        _mat, _den = _resolve_item_material(lz_name, zone_material_map, default_material, default_density)
        item = {
            "id": len(material_data) + 1,
            "load_zone": lz_name,
            "dump_zone": dz_name,
            "route": "",
            "auto_generate_route": True,
            "material": _mat,
            "density": _den,
            "num_of_hauler": num_haulers,
            "assigned_machine_type": "Hauler",
            "multiple_routes": False,
            "hauler_group_id": group_id,
        }
```

In `create_material_schedule_data`:
- Add the same `zone_material_map` param to the signature.
- Pass `zone_material_map=zone_material_map` into its internal `create_material_schedule_from_trips(...)` delegation.
- In its fallback route-based loop, replace the per-item `material`/`density` the same way: `_mat, _den = _resolve_item_material(lz_name, zone_material_map, default_material, default_density)` then set `"material": _mat, "density": _den`.

In `create_operations_structure`:
- Add the `zone_material_map` param to the signature.
- Pass `zone_material_map=zone_material_map` into its `create_material_schedule_data(...)` call.

Ensure `Tuple` is imported in operations.py's typing import.

- [ ] **Step 4: Run new test + golden gate**

Run: `cd backend && uv run pytest tests/test_zone_materials.py -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q`
Expected: pass; golden byte-identical.

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simgen/operations.py backend/tests/test_zone_materials.py
git commit -m "feat(G): per-zone material/density in schedule builders"
```

---

### Task 4: Thread zone_material_map through create_model (model.py)

**Files:**
- Modify: `backend/scripts/simgen/model.py` — `create_model` (signature ~273-274) and its two `create_operations_structure(...)` calls (~588-596 and ~771-781).

**Interfaces:**
- Consumes: `create_operations_structure(..., zone_material_map=...)` (Task 3).
- Produces: `create_model(..., zone_material_map=None)` threaded into both `create_operations_structure` calls.

- [ ] **Step 1: Add the param + thread it**

In `model.py`, add to the `create_model` signature (after `density: float = DEFAULT_MATERIAL_DENSITY,` at line 274):

```python
    zone_material_map: Optional[Dict[str, "Tuple[str, float]"]] = None,
```

Add `zone_material_map=zone_material_map,` to BOTH `create_operations_structure(...)` calls (the one at ~588-596 and the rebuild at ~771-781). Ensure `Optional`, `Dict`, `Tuple` are imported in model.py.

- [ ] **Step 2: Golden gate (no test needed — covered end-to-end in Task 5)**

Run: `cd backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q`
Expected: byte-identical (param defaults `None`).

- [ ] **Step 3: Commit**

```bash
git add backend/scripts/simgen/model.py
git commit -m "feat(G): thread zone_material_map through create_model"
```

---

### Task 5: process_site accepts zone_materials, resolves, threads, warns (simulation_generator.py)

**Files:**
- Modify: `backend/scripts/simulation_generator.py` — `process_site` signature (~305-330), material resolution block (~446-449), `create_model` call (~534-541), `create_des_inputs` call (~605-611).
- Test: `backend/tests/test_zone_materials.py` (append an end-to-end check via the golden generator helper, or a focused model+des assembly check).

**Interfaces:**
- Consumes: `resolve_zone_material_assignment` (Task 1); `create_model(..., zone_material_map=)` (Task 4); `create_des_inputs(..., material_catalog=, zone_id_to_key=, zone_material_map=)` (Task 2).
- Produces: `process_site(..., zone_materials: Optional[Dict[int, str]] = None)`. Calls the resolver after zones are detected; threads `resolution.zone_name_to_md` into `create_model`; threads `resolution.catalog`, `resolution.zone_id_to_key`, `resolution.zone_name_to_md` into `create_des_inputs`; prints each `resolution.warnings` line.

- [ ] **Step 1: Add the param + resolve + thread**

(a) Add to `process_site` signature (after `material: str = DEFAULT_MATERIAL,` at line 329):

```python
    zone_materials: Optional[Dict[int, str]] = None,
```

(b) The resolver needs detected load zones, which exist after `create_model` builds them OR from the zone-detection step. The detected `load_zones` list is available before `create_model` (it's passed into `create_model` at line 536 as `load_zones`). Immediately before the `create_model` call (line 534), add:

```python
    # Per-zone material resolution (G). With no zone_materials this yields the
    # single site-wide material and a 1-entry catalog — byte-identical to before.
    from backend.scripts.simgen.loaders import resolve_zone_material_assignment
    _zone_res = resolve_zone_material_assignment(load_zones, zone_materials, material, materials)
    for _w in _zone_res.warnings:
        print(f"  Warning: {_w}")
```

(Use the already-loaded `materials` from line 447 and `load_zones` from the detection step. Confirm the variable holding detected load zones at this point is named `load_zones`; if it is named differently, use that name.)

(c) Add `zone_material_map=_zone_res.zone_name_to_md,` to the `create_model(...)` call (lines 534-541).

(d) Add to the `create_des_inputs(...)` call (lines 605-611):

```python
            material_catalog=_zone_res.catalog,
            zone_id_to_key=_zone_res.zone_id_to_key,
            zone_material_map=_zone_res.zone_name_to_md,
```

- [ ] **Step 2: Write an end-to-end failing test**

Append to `backend/tests/test_zone_materials.py` a test that drives `process_site` through the golden generator's small fixture with a two-zone material map and asserts the written `des_inputs` has a 2-entry catalog and per-zone refs. Use the existing golden generator plumbing:

```python
class TestProcessSitePerZone(unittest.TestCase):
    def test_two_zone_materials_produce_multi_catalog(self):
        import tempfile, json, os as _os
        import tests.golden.generate_golden as gg

        # Discover the detected load-zone ids from a baseline (no-map) export first,
        # then assign a distinct material to the second zone and re-export.
        with tempfile.TemporaryDirectory() as d0:
            gg.export_to(d0)  # default single-material export
            base = gg.read_export(d0)
        lz_ids = sorted(z["id"] for z in base["des_inputs"]["load_zones"])
        if len(lz_ids) < 2:
            self.skipTest("baseline site has <2 load zones")

        with tempfile.TemporaryDirectory() as d1:
            gg.export_to(d1, zone_materials={lz_ids[1]: "iron_ore"})
            out = gg.read_export(d1)
        cat = out["des_inputs"]["material_properties"]
        self.assertIn("iron_ore_2100", cat)
        lz = {z["id"]: z for z in out["des_inputs"]["load_zones"]}
        self.assertEqual(lz[lz_ids[1]]["material"], ["iron_ore_2100"])
```

This requires `generate_golden.export_to` to accept a `zone_materials` kwarg — add that in Task 7 Step 1 (the generator change). If executing Tasks strictly in order, mark this test `@unittest.skip` until Task 7 lands the generator kwarg, then un-skip; OR move this test into Task 7. **Recommended: implement the `export_to(zone_materials=None)` kwarg as the first action here (it is a one-line passthrough to `process_site`)** — see Task 7 Step 1 for the exact change, and apply it now so this test runs.

- [ ] **Step 3: Run end-to-end test + golden gate**

Run: `cd backend && uv run pytest tests/test_zone_materials.py -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q`
Expected: per-zone test passes; golden byte-identical (no-map path unchanged).

- [ ] **Step 4: Re-confirm E-3 xfail still trips**

Run: `cd backend && uv run pytest tests/test_routing.py::TestRouteScheduleCoherence -q`
Expected: still `xfailed` (G does not touch the collapse cause).

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simulation_generator.py backend/tests/golden/generate_golden.py backend/tests/test_zone_materials.py
git commit -m "feat(G): process_site resolves + threads per-zone materials"
```

---

### Task 6: API — validate zone_materials values, thread through, enrich export-complete (app.py)

**Files:**
- Modify: `backend/app.py` — `_validate_export_config` (~130-154) or a sibling validator for `zone_materials`; the `export_files` POST handler (~630-676); `process_export` thread target (~437-548) to pass `zone_materials`; the export-complete event/`ExportFiles` to include detected `load_zones`.
- Test: `backend/tests/test_app.py` (append `TestZoneMaterialsValidation`).

**Interfaces:**
- Consumes: `process_site(..., zone_materials=)` (Task 5); `validate_material_name` / `MATERIALS` (already in app.py).
- Produces: POST `/api/export` accepts `config.zone_materials` (`{ "<load_zone_id>": "<material_name>" }`). Each VALUE is validated against the materials catalog — unknown → 400 listing valid names, BEFORE the job thread starts. Keys are not validated (zones unknown until detection). The export-complete SSE event and `ExportFiles` gain `load_zones: [{id, name, hint}]` from the produced `des_inputs`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_app.py`:

```python
class TestZoneMaterialsValidation(unittest.TestCase):
    """G: zone_materials VALUES are validated (unknown material -> 400 before job).
    KEYS are not validated here (load zones unknown until detection runs)."""

    def setUp(self):
        app_module.export_status.clear()

    def tearDown(self):
        app_module.export_status.clear()

    def _post(self, zone_materials):
        from litestar.testing import TestClient

        class _NoThread:
            daemon = True

            def start(self):
                pass

        with mock.patch.object(app_module.threading, "Thread",
                               side_effect=lambda *a, **kw: _NoThread()):
            with TestClient(app=app_module.app) as client:
                return client.post("/api/export", json={
                    "site_name": "TestSite",
                    "config": {"material": "copper_ore", "zone_materials": zone_materials},
                })

    def test_unknown_material_value_returns_400(self):
        resp = self._post({"1": "unobtainium"})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("unobtainium", resp.text)

    def test_known_material_values_accepted(self):
        resp = self._post({"1": "copper_ore", "2": "iron_ore"})
        self.assertEqual(resp.status_code, 202, resp.text)

    def test_stale_key_is_accepted_at_api_boundary(self):
        # A key that may not match a detected zone is NOT a 400 (warn+default at runtime).
        resp = self._post({"9999": "iron_ore"})
        self.assertEqual(resp.status_code, 202, resp.text)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd backend && uv run pytest tests/test_app.py::TestZoneMaterialsValidation -q`
Expected: FAIL — `zone_materials` not handled (likely 202 for the unknown-value case, which is wrong).

- [ ] **Step 3: Implement zone_materials validation + passthrough**

(a) In `app.py`, add a helper near `_resolve_material` (line 114):

```python
def _validate_zone_materials(raw):
    """Validate a zone_materials map's VALUES against the materials catalog.

    Returns (zone_materials_or_None, error_response). Keys are coerced to int;
    each value must be a known material name when the catalog is loaded. Unknown
    value -> (None, 400). Keys are NOT checked against detected zones (zones are
    unknown until the job runs) — an unmatched key is handled at runtime as
    warn + site default.
    """
    if not raw:
        return None, None
    if not isinstance(raw, dict):
        return None, _json({"error": "Invalid config: zone_materials must be an object"}, 400)
    resolved = {}
    for k, v in raw.items():
        try:
            zid = int(k)
        except (TypeError, ValueError):
            return None, _json({"error": f"Invalid config: zone_materials key '{k}' must be an integer zone id"}, 400)
        if MATERIALS:
            try:
                v = validate_material_name(v, MATERIALS)
            except ValueError as e:
                return None, _json({"error": str(e)}, 400)
        resolved[zid] = v
    return resolved, None
```

(b) In the `export_files` POST handler (after `_resolve_material(...)` at line 669, before the thread spawn), add:

```python
    zone_materials, zm_err = _validate_zone_materials((config or {}).get("zone_materials"))
    if zm_err is not None:
        return zm_err
```

and pass `zone_materials=zone_materials` into the `process_export(...)` thread args (line ~696) and onward into `process_site(...)` (in `process_export` at line ~509, add `zone_materials=zone_materials`). Add `zone_materials` to the `process_export` signature (line ~452, default `None`).

(c) Export-complete enrichment: where the SSE completion event / `ExportFiles` is assembled after `process_site` returns the produced `des_inputs` (or by reading the written `des_inputs` file), include a compact `load_zones` list:

```python
    load_zones_summary = [
        {"id": z["id"], "name": z["name"],
         "hint": z.get("detected_location") or z.get("centroid")}
        for z in des_inputs.get("load_zones", [])
    ]
```

Attach `load_zones_summary` to the export-complete event payload and to the `ExportFiles` result object. (Locate the exact assembly point in `process_export`; the produced `des_inputs` dict is available there. If only file paths are returned, read the written `des_inputs` JSON and extract `load_zones`.)

**BINDING (proxy audit condition 1):** `load_zones_summary` lives ONLY in the API/SSE response layer (the completion event + `ExportFiles`). It must NEVER be written into the serialized `model.json` / `des_inputs.json` / `ledger.json` artifacts. Build it from a READ of the in-memory `des_inputs` (or the already-written file) — do NOT add a `load_zones`/`load_zones_summary` key to the `des_inputs` dict that gets serialized. The existing golden (`baseline.json`, no-map path) must stay byte-identical; the audit verifies this specifically. Do not re-run detection — read what `process_site` already produced.

- [ ] **Step 4: Run new tests + full suite + golden**

```bash
cd backend && uv run pytest tests/test_app.py::TestZoneMaterialsValidation -q
cd backend && uv run pytest tests/ -q
cd backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: new tests pass; full suite green (prior + Task 1-5 + these), golden byte-identical.

- [ ] **Step 5: Commit**

```bash
git add backend/app.py backend/tests/test_app.py
git commit -m "feat(G): API validates zone_materials values + enriches export-complete with zones"
```

---

### Task 7: Multi-material golden fixture + determinism + edge-case tests

**Files:**
- Modify: `backend/tests/golden/generate_golden.py` — `export_to(output_dir, zone_materials=None)` kwarg + a `MULTI_*` entry point.
- Create: `backend/tests/golden/baseline_multi_material.json`.
- Test: `backend/tests/test_zone_materials.py` (append determinism + all-default + single-material assertions); reuse `tests/test_golden.py` pattern.

**Interfaces:**
- Consumes: `process_site(..., zone_materials=)` (Task 5).
- Produces: a committed multi-material baseline + tests that pin per-zone coherence, ≥3-run determinism, all-default-collapse byte-identical, single-material id:1.

- [ ] **Step 1: Add `zone_materials` kwarg to the generator**

In `backend/tests/golden/generate_golden.py`, thread a `zone_materials` kwarg from `export_to(...)` into its `process_site(...)` call (one passthrough arg). Keep the default `None` so the existing single-material baseline is unaffected.

- [ ] **Step 2: Generate + commit the multi-material baseline**

Add a helper (e.g. `MULTI_ZONE_MATERIALS` chosen from the baseline's detected load-zone ids — assign `iron_ore` to one zone, leave the rest default) and a `generate_multi()` that writes `baseline_multi_material.json`. Run it once:

```bash
cd backend && uv run python -m tests.golden.generate_golden --multi
```

Commit the produced `baseline_multi_material.json`.

- [ ] **Step 3: Write the golden + determinism + edge tests**

Append to `backend/tests/test_zone_materials.py`:

```python
class TestMultiMaterialGolden(unittest.TestCase):
    def test_multi_material_matches_baseline(self):
        import tempfile, json
        import tests.golden.generate_golden as gg
        with tempfile.TemporaryDirectory() as d:
            gg.export_to(d, zone_materials=gg.MULTI_ZONE_MATERIALS)
            out = gg.read_export(d)
        with open(gg.MULTI_BASELINE_PATH) as f:
            baseline = json.load(f)
        self.assertEqual(json.dumps(out, sort_keys=True), json.dumps(baseline, sort_keys=True))

    def test_multi_material_deterministic_3_runs(self):
        import tempfile, json
        import tests.golden.generate_golden as gg
        dumps = []
        for _ in range(3):
            with tempfile.TemporaryDirectory() as d:
                gg.export_to(d, zone_materials=gg.MULTI_ZONE_MATERIALS)
                dumps.append(json.dumps(gg.read_export(d), sort_keys=True))
        self.assertEqual(dumps[0], dumps[1])
        self.assertEqual(dumps[1], dumps[2])

    def test_all_default_map_is_byte_identical_to_no_map(self):
        import tempfile, json
        import tests.golden.generate_golden as gg
        with tempfile.TemporaryDirectory() as d0:
            gg.export_to(d0)
            none_dump = json.dumps(gg.read_export(d0), sort_keys=True)
        # Build an all-default map over the detected zones.
        base = json.loads(none_dump)
        all_default = {z["id"]: "copper_ore" for z in base["des_inputs"]["load_zones"]}
        with tempfile.TemporaryDirectory() as d1:
            gg.export_to(d1, zone_materials=all_default)
            map_dump = json.dumps(gg.read_export(d1), sort_keys=True)
        self.assertEqual(none_dump, map_dump)

    def test_single_material_catalog_is_id_1(self):
        import tempfile
        import tests.golden.generate_golden as gg
        with tempfile.TemporaryDirectory() as d:
            gg.export_to(d)
            out = gg.read_export(d)
        cat = out["des_inputs"]["material_properties"]
        self.assertEqual(len(cat), 1)
        self.assertEqual(next(iter(cat.values()))["id"], 1)
```

(`MULTI_ZONE_MATERIALS`, `MULTI_BASELINE_PATH` are defined in `generate_golden.py` in Step 2. Confirm `gg.MULTI_ZONE_MATERIALS` keys are `copper_ore`'s default site material; only the assigned zone differs.)

- [ ] **Step 4: Run the full new suite + existing golden + E-3 xfail**

```bash
cd backend && uv run pytest tests/test_zone_materials.py -q
cd backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q
cd backend && uv run pytest tests/test_routing.py::TestRouteScheduleCoherence -q
cd backend && uv run pytest tests/ -q
```
Expected: all green; existing golden byte-identical; E-3 still `xfailed`; full suite passes.

- [ ] **Step 5: Commit**

```bash
git add backend/tests/golden/generate_golden.py backend/tests/golden/baseline_multi_material.json backend/tests/test_zone_materials.py
git commit -m "test(G): multi-material golden + determinism + all-default/single-material edges"
```

---

### Task 8: Frontend types — zone_materials + load_zones (types.ts)

**Files:**
- Modify: `frontend/src/types.ts` — `exportConfigSchema`, `exportEventSchema`, `ExportFiles`.

**Interfaces:**
- Consumes: nothing.
- Produces: `exportConfigSchema` gains `zone_materials: z.record(z.string(), z.string()).optional()`; a `loadZoneSummarySchema = z.object({ id: z.number(), name: z.string(), hint: z.unknown().optional() })`; the export event / files expose `load_zones: z.array(loadZoneSummarySchema).optional()`.

- [ ] **Step 1: Add the schemas**

In `frontend/src/types.ts`:
- Add to the `exportConfigSchema` object (line 61+): `zone_materials: z.record(z.string(), z.string()).optional(),`
- Add near the materials schema:

```ts
export const loadZoneSummarySchema = z.object({
  id: z.number(),
  name: z.string(),
  hint: z.unknown().optional(),
})
export type LoadZoneSummary = z.infer<typeof loadZoneSummarySchema>
```
- Add `load_zones: z.array(loadZoneSummarySchema).optional(),` to `exportEventSchema` (line 74+) and, if `ExportFiles`/`exportFilesSchema` (line 9) is where the completion result is parsed, add the same optional field there.

- [ ] **Step 2: Typecheck**

Run: `cd frontend && pnpm typecheck`
Expected: exit 0.

- [ ] **Step 3: Commit**

```bash
git add frontend/src/types.ts
git commit -m "feat(G): frontend types for zone_materials + load_zones"
```

---

### Task 9: Per-zone material UI (ExportPanel.tsx) — ui-ux-pro-max

**REQUIRED SKILL:** Use **ui-ux-pro-max** to design and build this UI. CAT design system (cat.yellow #FFCD11, ink, Roboto Condensed/Noto Sans, 2-4px radii). The implementer dispatched for this task must invoke ui-ux-pro-max first and follow its accessibility/interaction rules (44px targets, visible labels, focus rings, semantic dropdowns).

**Files:**
- Modify: `frontend/src/components/ExportPanel.tsx`.
- Test: `frontend/src/components/__tests__/ExportPanel.test.tsx` (append).

**Interfaces:**
- Consumes: `LoadZoneSummary` + `zone_materials` (Task 8); `Material` list (already fetched from `/api/materials`); the export-complete event's `load_zones` (Task 6).
- Produces: a per-load-zone material section that appears only after a successful export has surfaced this site's load zones (held in component state); each row shows the zone label (name + hint) and a material `<select>` defaulting to the site-wide material; on Start Export the panel POSTs `config.zone_materials` keyed by `load_zone_id` (omitting zones left at the site default to keep the all-default case byte-identical). A short caveat line states that per-zone assignments are reliable only when the refine export uses the same detection config.

- [ ] **Step 1: Capture load zones from the export-complete event**

Add state `const [lastZones, setLastZones] = useState<LoadZoneSummary[]>([])`. In the SSE completion handler, after parsing the event with `exportEventSchema`, set `setLastZones(parsed.load_zones ?? [])`. Reset/keep across the session per ruling 1 (before any export, `lastZones` is empty → section hidden).

- [ ] **Step 2: Render the per-zone section (ui-ux-pro-max)**

When `lastZones.length > 0` and materials are ready, render a collapsible "Per-zone materials (optional)" section: one row per zone, label = `${zone.name}` (+ a muted hint when present), and a CAT-styled `<select>` (reuse the existing material `<select>` styling at ExportPanel.tsx ~773) with options from `materials`, default value = `selectedMaterial` (the site-wide pick). Store choices in `const [zoneMaterials, setZoneMaterials] = useState<Record<number, string>>({})`. Above the rows, a muted caveat: "Per-zone assignments apply to the zones detected in the last export. Changing detection settings can shift zone ids."

- [ ] **Step 3: POST zone_materials (omit defaults)**

In the export submit builder, add to the posted `config`:

```ts
const zm: Record<string, string> = {}
for (const z of lastZones) {
  const m = zoneMaterials[z.id]
  if (m && m !== selectedMaterial) zm[String(z.id)] = m
}
if (Object.keys(zm).length > 0) config.zone_materials = zm
```

This keeps an all-default selection from sending a map (preserves the byte-identical no-map path end-to-end).

- [ ] **Step 4: Add Vitest tests**

Append to `frontend/src/components/__tests__/ExportPanel.test.tsx`: a test that renders ExportPanel, drives a mock export-complete event carrying `load_zones: [{id:1,name:'Load zone 1'},{id:2,name:'Load zone 2'}]`, and asserts (a) the per-zone section appears with both zone labels, (b) the per-zone selects default to the site material. (Use the existing MockEventSource — extend it to dispatch a `complete` message in this test.)

- [ ] **Step 5: Typecheck + tests**

```bash
cd frontend && pnpm typecheck && pnpm test
```
Expected: exit 0; all tests pass (prior 7 + new).

- [ ] **Step 6: Commit**

```bash
git add frontend/src/components/ExportPanel.tsx frontend/src/components/__tests__/ExportPanel.test.tsx
git commit -m "feat(G): per-zone material UI (ui-ux-pro-max)"
```

---

### Task 10: Task report

**Files:**
- Create: `.superpowers/sdd/task-g-report.md`.

- [ ] **Step 1:** Write the report: status, all commit hashes (`git log --oneline`), test summary (backend count incl. new `test_zone_materials.py`, golden byte-identical for the no-map path, multi-material golden green, determinism ≥3 runs, E-3 xfail intact; frontend typecheck + Vitest count), the zone-discovery transport decision (load zones surfaced via the export-complete event; no new detection endpoint), and any deviations.

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| `zone_materials` keyed by load_zone_id; site material = universal default | T1 (resolver), T5 (process_site), T6 (API) |
| Per-zone dropdowns from last successful export's zones; unavailable before any export | T6 (enrich event), T9 (UI) |
| No new detection endpoint | T6 (reuse export-complete event) |
| Unmatched key → warn + site default (not 400, not silent) | T1 (warnings), T5 (print), T6 (keys not validated) |
| Caveat + zone labels in UI | T9 |
| Catalog key `name_int(density)`; ids 1..N by sorted name | T1 |
| Each load-zone ref = its catalog key | T2 |
| No map → byte-identical existing golden | T1–T7 golden gates |
| Every load-zone ref resolves to a catalog entry | T2 |
| Catalog density = loose × 1000 | T1 (resolve_material_density) |
| Dump zones carry no material | T2 (unchanged dump-zone block) |
| Per-zone schedule↔catalog↔ref coherence | T3, T5, T7 |
| Catalog = exactly the distinct assigned materials | T1 (`test_catalog_is_exactly_distinct_assigned`) |
| Determinism ≥3 runs byte-identical | T7 |
| Unknown material VALUE → 400 fail-fast listing valid names | T6 |
| All-default-collapse byte-identical | T7 |
| Single-material id:1 stability | T1, T7 |
| E-3 xfail still trips | T5 Step 4, T7 Step 4 |
| Per-LOAD-zone only; no per-truck tonnage | scope fence (no task touches tonnage) |

**Placeholder scan:** new functions and tests are given in full; existing-function changes are precise before/after edits at cited line ranges. One soft spot — the exact export-complete assembly point in `app.py` (T6 Step 3) and the detected-`load_zones` variable name in `process_site` (T5 Step 1b) must be confirmed against the live code by the implementer; both are explicitly flagged.

**Type consistency:** `zone_material_map` is `Dict[str, Tuple[str, float]]` (keyed by zone NAME) everywhere it's threaded (operations, des, model); `zone_id_to_key` is `Dict[int, str]` (keyed by zone ID) used only for DES load-zone refs; `zone_materials` (API/process_site input) is `Dict[int, str]`. These three are distinct and never conflated. `material_catalog` is `Dict[str, Dict]` matching `build_material_catalog`'s return.

**Design decision flagged for proxy audit:** zone discovery uses the **export-complete event payload** (+ `ExportFiles`) to carry detected `load_zones` to the frontend, held in session state — NOT a new endpoint and NOT cross-reload persistence. This honours "no new detection endpoint" and "unavailable before any export exists," and YAGNI-defers cross-reload persistence (re-export rediscovers). The proxy should confirm this transport at audit.
