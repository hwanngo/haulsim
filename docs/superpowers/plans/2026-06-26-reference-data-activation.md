# Reference Data Activation (material density) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make material density data-driven from `reference_data/materials.json`, selectable per export (default `copper_ore`), with a single coherent material catalog across `des_inputs.json` (catalog, load-zone refs, schedule items).

**Architecture:** Add a materials loader + density resolver + catalog helpers to `simulation_generator.py`. Resolve the chosen material's loose density (t/m³ × 1000 → kg/m³) once in `process_site`, then thread `material` (internal name) + `density` (kg/m³) through both output builders so the catalog, load-zone material refs, and schedule items all reference one coherent entry. Validate the material name at the API boundary (unknown → 400).

**Tech Stack:** Python 3.14, Litestar, pytest/unittest (tests run under pytest), uv. No new dependencies.

## Global Constraints

- Output `density` unit is **kg/m³** (preserve existing contract): `loose_density_tpm3 × 1000`.
- `TONNES_PER_M3_TO_KG_PER_M3 = 1000.0`; `DEFAULT_MATERIAL = "copper_ore"`; retain `DEFAULT_MATERIAL_DENSITY = 1960.19` as fallback only.
- Material **name** (internal key, e.g. `"copper_ore"`) is the value used in ALL join-participating fields (catalog `material`, schedule `material`, key prefix). **No `display_name` in output.**
- Catalog key scheme: `f"{name}_{int(density)}"` → `"copper_ore_1600"`.
- Single chosen material → exactly **one** catalog entry; drop hardcoded `Waste_1800`; repoint all load-zone refs at the one key.
- Default-path output stays byte-stable EXCEPT the allow-listed material-referential fields: `material_properties` (keys+entries), load-zone `material` refs, schedule `material`/`density`.
- Omitted material → default (not an error); unknown material via config → HTTP 400 before the job starts.
- Tests live in `backend/tests/`, `unittest.TestCase` style, `import simulation_generator as sg` after sys.path setup (mirror `test_simulation_generator.py`).
- Run tests with: `cd backend && uv run pytest tests/ -v` (full suite must stay green).
- Material loose densities (kg/m³ after ×1000): copper_ore 1600.0, iron_ore 2100.0, gold_ore 1800.0, coal 1000.0, overburden 1700.0.

---

### Task 1: Materials loader, density resolver, and catalog helpers

**Files:**
- Modify: `backend/scripts/simulation_generator.py` (add constants near line 156; add functions after `load_machines_list` ~line 332)
- Test: `backend/tests/test_reference_data.py` (create)

**Interfaces:**
- Produces:
  - `DEFAULT_MATERIAL: str = "copper_ore"`
  - `TONNES_PER_M3_TO_KG_PER_M3: float = 1000.0`
  - `MATERIALS_PATH: str` (module constant)
  - `load_materials(materials_path: Optional[str] = None) -> Dict[str, Any]`
  - `resolve_material_density(material_name: str, materials: Optional[Dict] = None) -> float`
  - `validate_material_name(material_name: str, materials: Dict) -> str` (returns canonical name; raises `ValueError` listing valid names if unknown)
  - `material_catalog_key(name: str, density: float) -> str`
  - `build_material_properties(name: str, density: float) -> Dict[str, Dict]`

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_reference_data.py`:

```python
"""Tests for reference-data (materials.json) activation in simulation_generator."""
import os
import sys
import unittest

BACKEND_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)
sys.path.insert(0, os.path.normpath(os.path.join(BACKEND_DIR, "..")))
sys.path.insert(0, os.path.join(BACKEND_DIR, "scripts"))

import simulation_generator as sg  # noqa: E402


class TestMaterialsLoader(unittest.TestCase):
    def test_load_materials_returns_five_materials(self):
        materials = sg.load_materials()
        names = {m["name"] for m in materials.get("materials", [])}
        self.assertEqual(
            names,
            {"copper_ore", "iron_ore", "gold_ore", "coal", "overburden"},
        )

    def test_load_materials_missing_file_returns_empty(self):
        result = sg.load_materials("/nonexistent/materials.json")
        self.assertEqual(result, {})


class TestDensityResolution(unittest.TestCase):
    def test_default_material_is_copper_ore(self):
        self.assertEqual(sg.DEFAULT_MATERIAL, "copper_ore")

    def test_copper_ore_loose_density_kg_m3(self):
        # 1.6 t/m3 * 1000 = 1600.0 kg/m3 (NOT 1.6, NOT t/m3)
        self.assertEqual(sg.resolve_material_density("copper_ore"), 1600.0)

    def test_iron_ore_override_density(self):
        self.assertEqual(sg.resolve_material_density("iron_ore"), 2100.0)

    def test_case_insensitive_lookup(self):
        self.assertEqual(sg.resolve_material_density("COPPER_ORE"), 1600.0)

    def test_unknown_material_falls_back_to_default_constant(self):
        self.assertEqual(
            sg.resolve_material_density("unobtainium"),
            sg.DEFAULT_MATERIAL_DENSITY,
        )

    def test_missing_loose_density_field_falls_back(self):
        materials = {"materials": [{"name": "weird"}]}  # no loose_density_tpm3
        self.assertEqual(
            sg.resolve_material_density("weird", materials),
            sg.DEFAULT_MATERIAL_DENSITY,
        )


class TestMaterialValidation(unittest.TestCase):
    def test_known_material_returns_canonical_name(self):
        materials = sg.load_materials()
        self.assertEqual(sg.validate_material_name("copper_ore", materials), "copper_ore")

    def test_unknown_material_raises_with_valid_list(self):
        materials = sg.load_materials()
        with self.assertRaises(ValueError) as ctx:
            sg.validate_material_name("unobtainium", materials)
        self.assertIn("copper_ore", str(ctx.exception))


class TestCatalogHelpers(unittest.TestCase):
    def test_catalog_key_embeds_int_density(self):
        self.assertEqual(sg.material_catalog_key("copper_ore", 1600.0), "copper_ore_1600")

    def test_build_material_properties_single_entry(self):
        catalog = sg.build_material_properties("copper_ore", 1600.0)
        self.assertEqual(list(catalog.keys()), ["copper_ore_1600"])
        entry = catalog["copper_ore_1600"]
        self.assertEqual(entry["material"], "copper_ore")
        self.assertEqual(entry["density"], 1600.0)
        self.assertEqual(entry["id"], 1)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_reference_data.py -v`
Expected: FAIL — `AttributeError: module 'simulation_generator' has no attribute 'load_materials'`.

- [ ] **Step 3: Write minimal implementation**

In `simulation_generator.py`, near the other reference-data path constants (~line 99, after `MACHINES_LIST_PATH`):

```python
# Materials reference file (bulk material densities etc.)
MATERIALS_PATH = os.path.join(reference_data_resolved, "materials.json")
```

Near the density constant (~line 155), replace/extend:

```python
# Default material density (kg/m^3) used only as a fallback when a material or
# its loose_density_tpm3 field is absent from materials.json.
DEFAULT_MATERIAL_DENSITY = 1960.19
# Default material name (must be a real reference_data/materials.json entry).
DEFAULT_MATERIAL = "copper_ore"
# materials.json densities are tonnes/m^3; the DES output contract is kg/m^3.
TONNES_PER_M3_TO_KG_PER_M3 = 1000.0
```

After `load_machines_list` (~line 332), add:

```python
def load_materials(materials_path: Optional[str] = None) -> Dict[str, Any]:
    """Load reference_data/materials.json. Returns {} (no raise) if absent."""
    if materials_path is None:
        materials_path = MATERIALS_PATH
    elif not os.path.isabs(materials_path):
        materials_path = os.path.join(backend_dir, materials_path)

    if os.path.exists(materials_path):
        try:
            with open(materials_path, "r", encoding="utf-8") as f:
                materials = json.load(f)
            print(f"  Loaded materials from: {materials_path}")
            return materials
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
            print(f"  Warning: Could not load materials ({type(e).__name__}): {e}")
    else:
        print(f"  Materials file not found: {materials_path}; using default density")
    return {}


def _material_entries(materials: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not materials:
        return []
    return materials.get("materials", []) or []


def _find_material(material_name: str, materials: Optional[Dict[str, Any]]) -> Optional[Dict]:
    target = (material_name or "").strip().lower()
    for entry in _material_entries(materials):
        if str(entry.get("name", "")).strip().lower() == target:
            return entry
    return None


def resolve_material_density(
    material_name: str, materials: Optional[Dict[str, Any]] = None
) -> float:
    """Loose density in kg/m^3 for material_name from materials.json.

    Falls back to DEFAULT_MATERIAL_DENSITY (with a warning) when the material or
    its loose_density_tpm3 field is missing.
    """
    if materials is None:
        materials = load_materials()
    entry = _find_material(material_name, materials)
    if entry is None:
        print(f"  Warning: material '{material_name}' not in materials.json; "
              f"using default density {DEFAULT_MATERIAL_DENSITY}")
        return DEFAULT_MATERIAL_DENSITY
    loose = entry.get("loose_density_tpm3")
    if loose is None:
        print(f"  Warning: material '{material_name}' has no loose_density_tpm3; "
              f"using default density {DEFAULT_MATERIAL_DENSITY}")
        return DEFAULT_MATERIAL_DENSITY
    return float(loose) * TONNES_PER_M3_TO_KG_PER_M3


def validate_material_name(material_name: str, materials: Dict[str, Any]) -> str:
    """Return the canonical material name, or raise ValueError listing valid names."""
    entry = _find_material(material_name, materials)
    if entry is not None:
        return str(entry["name"])
    valid = sorted(str(e.get("name")) for e in _material_entries(materials))
    raise ValueError(
        f"Unknown material '{material_name}'. Valid materials: {', '.join(valid)}"
    )


def material_catalog_key(name: str, density: float) -> str:
    """Catalog key '<name>_<int(density)>', e.g. 'copper_ore_1600'."""
    return f"{name}_{int(density)}"


def build_material_properties(name: str, density: float) -> Dict[str, Dict]:
    """Single-material des_inputs material_properties catalog."""
    return {material_catalog_key(name, density): {
        "id": 1, "material": name, "density": density,
    }}
```

(If `List`/`Optional`/`Dict`/`Any` are not already imported from `typing`, they are — the file uses them throughout.)

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_reference_data.py -v`
Expected: PASS (all 12 tests).

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simulation_generator.py backend/tests/test_reference_data.py
git commit -m "feat(A): materials loader, density resolver, catalog helpers"
```

---

### Task 2: Thread material/density through the DES path (catalog + zone refs + schedule)

**Files:**
- Modify: `backend/scripts/simulation_generator.py`
  - `create_des_inputs` (def ~3999): add params, build catalog from chosen material, repoint load-zone refs, pass to `_create_des_operations`
  - load-zone ref literal (~4036): `"material": ["Ore_1700"]`
  - catalog literal (~4594): static `material_properties`
  - `_create_des_operations` (def ~3882) + its hardcoded item (~3968)
- Test: `backend/tests/test_reference_data.py` (add `TestDesInputsCoherence`)

**Interfaces:**
- Consumes: `build_material_properties`, `material_catalog_key`, `resolve_material_density`, `DEFAULT_MATERIAL` (Task 1).
- Produces: `create_des_inputs(..., material: str = DEFAULT_MATERIAL, density: Optional[float] = None) -> Dict` and `_create_des_operations(..., material: str = DEFAULT_MATERIAL, density: float = DEFAULT_MATERIAL_DENSITY)`.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_reference_data.py`:

```python
class TestDesInputsCoherence(unittest.TestCase):
    """Referential integrity across material_properties, zone refs, schedule items."""

    def _minimal_model(self):
        return {
            "nodes": [], "roads": [],
            "load_zones": [{"id": 1, "name": "LZ1"}],
            "dump_zones": [{"id": 1, "name": "DZ1"}],
        }

    def test_catalog_single_entry_for_chosen_material(self):
        des = sg.create_des_inputs(
            self._minimal_model(), machines={}, site_name="S",
            material="copper_ore", density=1600.0,
        )
        catalog = des["material_properties"]
        self.assertEqual(list(catalog.keys()), ["copper_ore_1600"])
        self.assertNotIn("Waste_1800", catalog)

    def test_load_zone_refs_resolve_to_catalog_key(self):
        des = sg.create_des_inputs(
            self._minimal_model(), machines={}, site_name="S",
            material="copper_ore", density=1600.0,
        )
        catalog_keys = set(des["material_properties"].keys())
        for lz in des["operations"]["map"]["load_zones"] if False else des.get("load_zones", []):
            pass  # structure-agnostic check below
        # locate load zones wherever they live in des_inputs and assert refs valid
        refs = _collect_zone_material_refs(des)
        self.assertTrue(refs, "expected at least one load-zone material ref")
        for ref in refs:
            self.assertIn(ref, catalog_keys)


def _collect_zone_material_refs(des):
    """Walk des_inputs for load-zone 'material' ref lists."""
    found = []
    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("material"), list):
                found.extend(o["material"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(des)
    return found
```

> Note: the exact location of load zones inside `create_des_inputs`' return value is what we assert against; `_collect_zone_material_refs` finds `material: [...]` lists anywhere, so the test is robust to the nesting. Adjust the `for lz ...` placeholder line out once you confirm structure (it is a no-op).

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_reference_data.py::TestDesInputsCoherence -v`
Expected: FAIL — `create_des_inputs()` got an unexpected keyword argument `material` (or catalog still contains `Waste_1800`).

- [ ] **Step 3: Write minimal implementation**

In `create_des_inputs` signature (~3999) add after `coordinates_in_meters`:

```python
    material: str = DEFAULT_MATERIAL,
    density: Optional[float] = None,
```

At the top of `create_des_inputs` body (after the docstring), resolve density if not given and compute the key:

```python
    if density is None:
        density = resolve_material_density(material)
    _catalog_key = material_catalog_key(material, density)
```

Replace the load-zone ref literal (~4036):

```python
            "material": [_catalog_key],
```

Replace the static catalog block (~4594-4596):

```python
        "material_properties": build_material_properties(material, density),
```

In the `_create_des_operations` call inside `create_des_inputs` (~4705), pass through:

```python
        "operations": _create_des_operations(
            ...,                       # existing args unchanged
            material=material,
            density=density,
        ),
```

In `_create_des_operations` signature (~3882) add:

```python
    material: str = DEFAULT_MATERIAL,
    density: float = DEFAULT_MATERIAL_DENSITY,
```

Replace the hardcoded schedule item literals (~3968-3969):

```python
                "material": material,
                "density": density,
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_reference_data.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simulation_generator.py backend/tests/test_reference_data.py
git commit -m "feat(A): coherent material catalog + zone refs + DES schedule density"
```

---

### Task 3: Thread material/density through the model path and `process_site`

**Files:**
- Modify: `backend/scripts/simulation_generator.py`
  - `create_material_schedule_data` wrapper call (~2671): pass `default_material`/`default_density`
  - `create_operations_structure` (def ~2643): add `material`/`density` params, forward to the wrapper call
  - `create_model` (def ~3170): add `material`/`density` params, forward to both `create_operations_structure` calls (~3468, ~3643)
  - `process_site` (def ~4724): add `material: str = DEFAULT_MATERIAL` param; load materials, resolve density once; pass `material`/`density` to `create_model` (~4945) and `create_des_inputs` (~5014)
- Test: `backend/tests/test_reference_data.py` (add `TestProcessSiteMaterial` — light, signature/threading level)

**Interfaces:**
- Consumes: Task 1 helpers, Task 2 `create_des_inputs(material, density)`.
- Produces: `process_site(..., material: str = DEFAULT_MATERIAL)`; `create_model(..., material, density)`; `create_operations_structure(..., material, density)`.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_reference_data.py`:

```python
import inspect


class TestProcessSiteMaterial(unittest.TestCase):
    def test_process_site_accepts_material_param(self):
        sig = inspect.signature(sg.process_site)
        self.assertIn("material", sig.parameters)
        self.assertEqual(sig.parameters["material"].default, sg.DEFAULT_MATERIAL)

    def test_create_operations_structure_threads_density(self):
        # default material/density should appear in schedule items via the wrapper
        items = sg.create_material_schedule_data(
            routes=[{"id": 1, "load_zone": 1, "dump_zone": 1, "name": "R1"}],
            load_zones=[{"id": 1, "name": "LZ1"}],
            dump_zones=[{"id": 1, "name": "DZ1"}],
            haulers=[{"group_id": 1, "number_of_haulers": 1}],
            default_material="copper_ore",
            default_density=1600.0,
        )
        for it in items:
            self.assertEqual(it["material"], "copper_ore")
            self.assertEqual(it["density"], 1600.0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_reference_data.py::TestProcessSiteMaterial -v`
Expected: FAIL — `process_site` has no `material` parameter.

- [ ] **Step 3: Write minimal implementation**

`create_operations_structure` (~2643) — add params after `machine_id_to_hauler_group`:

```python
    material: str = DEFAULT_MATERIAL,
    density: float = DEFAULT_MATERIAL_DENSITY,
```

The wrapper call inside it (~2671) — pass them:

```python
    material_data = create_material_schedule_data(
        routes, load_zones, dump_zones, haulers,
        telemetry_data=telemetry_data,
        coordinates_in_meters=coordinates_in_meters,
        machine_id_to_hauler_group=machine_id_to_hauler_group,
        default_material=material,
        default_density=density,
    )
```

`create_model` (~3170) — add params after `coordinates_in_meters`:

```python
    material: str = DEFAULT_MATERIAL,
    density: float = DEFAULT_MATERIAL_DENSITY,
```

Both `create_operations_structure(...)` calls inside `create_model` (~3468, ~3643) — add `material=material, density=density`.

`process_site` (~4724) — add after `coordinates_in_meters` param:

```python
    material: str = DEFAULT_MATERIAL,
```

Near the top of `process_site` (where `machines_list` is already resolved), resolve density once:

```python
    materials = load_materials()
    material = validate_material_name(material, materials) if materials else material
    material_density = resolve_material_density(material, materials)
```

The `create_model(...)` call (~4945) — add `material=material, density=material_density`.
The `create_des_inputs(...)` call (~5014) — add `material=material, density=material_density`.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_reference_data.py -v && cd backend && uv run pytest tests/ -v`
Expected: PASS (new tests + full suite green).

- [ ] **Step 5: Commit**

```bash
git add backend/scripts/simulation_generator.py backend/tests/test_reference_data.py
git commit -m "feat(A): thread material/density through create_model and process_site"
```

---

### Task 4: API wiring + validation (app.py)

**Files:**
- Modify: `backend/app.py`
  - Add `MATERIALS_PATH` resolution / import `load_materials`, `validate_material_name` from simulation_generator
  - Export flow (~396): read `config.get('material')`, validate before starting job → 400 on unknown; pass `material=` to `process_site`
  - Import+export flow (~300): same
- Test: `backend/tests/test_app.py` (add a validation test)

**Interfaces:**
- Consumes: `process_site(material=...)`, `validate_material_name`, `load_materials` (Tasks 1–3).

- [ ] **Step 1: Write the failing test**

Add to `backend/tests/test_app.py` (mirror existing client/test style there — inspect the file first for how the Litestar test client is built). Test that an export request with `config.material = "unobtainium"` returns HTTP 400 and the body mentions valid materials; a request omitting material succeeds (defaults). If `test_app.py` uses a different harness, follow it; the assertion content:

```python
def test_export_unknown_material_returns_400(test_client):
    resp = test_client.post("/api/export", json={
        "site_name": "AnySite",
        "config": {"material": "unobtainium"},
    })
    assert resp.status_code == 400
    assert "copper_ore" in resp.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd backend && uv run pytest tests/test_app.py -k material -v`
Expected: FAIL (currently 202/ignored, not 400).

- [ ] **Step 3: Write minimal implementation**

In `app.py`, import and resolve once at module load (near other reference-data imports ~line 47/76):

```python
from simulation_generator import load_materials, validate_material_name  # via existing sys.path
MATERIALS = load_materials()
```

In each export-start handler, before launching the background job, after reading `config`:

```python
    material = (config or {}).get("material") or DEFAULT_MATERIAL
    if MATERIALS:
        try:
            material = validate_material_name(material, MATERIALS)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
```

(Use the project's existing error type — Litestar `HTTPException`/`ClientException`; match what other 4xx paths in `app.py` use, e.g. the 409 concurrent-export path.) Pass `material=material` into the `process_site(...)` call in both the export (~396) and import+export (~300) flows.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd backend && uv run pytest tests/test_app.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app.py backend/tests/test_app.py
git commit -m "feat(A): validate export config material (400 on unknown), pass to process_site"
```

---

### Task 5: Field-level golden stability test

**Files:**
- Test: `backend/tests/test_reference_data.py` (add `TestGoldenStability`)
- Possibly create: `backend/tests/fixtures/des_inputs_baseline.json` (only if a deterministic small end-to-end export is feasible; otherwise assert structurally as below)

**Interfaces:**
- Consumes: full `process_site` / `create_des_inputs` path.

- [ ] **Step 1: Write the failing test**

The intent: prove the default path changed ONLY the allow-listed material-referential fields. Concretely, build a `des_inputs` two ways — once with the chosen default material, and assert the invariant set:

```python
class TestGoldenStability(unittest.TestCase):
    ALLOWLIST_KEYS = {"material", "density", "material_properties"}

    def test_only_material_fields_carry_material_data(self):
        model = {"nodes": [], "roads": [],
                 "load_zones": [{"id": 1, "name": "LZ1"}],
                 "dump_zones": [{"id": 1, "name": "DZ1"}]}
        des = sg.create_des_inputs(model, machines={}, site_name="S",
                                   material="copper_ore", density=1600.0)
        # catalog coherent
        self.assertEqual(list(des["material_properties"].keys()), ["copper_ore_1600"])
        # no literal legacy values survive anywhere
        blob = __import__("json").dumps(des)
        self.assertNotIn("Ore_1700", blob)
        self.assertNotIn("Waste_1800", blob)
        self.assertNotIn("1960.19", blob)
        # every zone material ref resolves
        for ref in _collect_zone_material_refs(des):
            self.assertIn(ref, des["material_properties"])
```

If a deterministic golden export fixture is producible from existing sample data (`sample_data/`), generate it once, commit it, and add a field-level diff asserting equality except `ALLOWLIST_KEYS`. Do NOT skip this test for a missing fixture — the structural assertions above are the minimum that always runs.

- [ ] **Step 2: Run test to verify it fails / passes**

Run: `cd backend && uv run pytest tests/test_reference_data.py::TestGoldenStability -v`
Expected: PASS after Tasks 2–3 (this is a guard/regression test; if it fails, a legacy literal survived — fix the straggler).

- [ ] **Step 3: (if a straggler is found) fix it**

`grep -n '"Ore"\|Ore_1700\|Waste_1800\|1960.19' backend/scripts/simulation_generator.py` — route any remaining output literal through the resolved values (the `DEFAULT_MATERIAL_DENSITY` constant definition and the fallback path are allowed to remain; output emission is not).

- [ ] **Step 4: Commit**

```bash
git add backend/tests/test_reference_data.py backend/tests/fixtures/ 2>/dev/null; git add backend/tests/test_reference_data.py
git commit -m "test(A): field-level material coherence + no-legacy-literal stability guard"
```

---

### Task 6: Documentation corrections

**Files:**
- Modify: `docs/application_architecture.md`
- Modify: `reference_data/materials.json` (top-level `description`)

- [ ] **Step 1: Fix architecture doc**

- §2 Project Structure: change the `webapp/` prefix to the real layout — `backend/` and `frontend/` are at repo root (no `webapp/` parent).
- Concrete next-step #1: change `DEFAULT_PAYLOAD_CAPACITY` → `DEFAULT_MATERIAL_DENSITY`, and reword to reflect that materials.json density is now consumed (mark the item done / move to "implemented"), noting `payload_tonnes` tonnage math remains the open follow-up.
- §6.4 / §3: note that `des_inputs.json` material density is now data-driven from `reference_data/materials.json` (loose density, kg/m³), with a single coherent material catalog.

- [ ] **Step 2: Fix materials.json caveat**

In the top-level `description`, remove "the current PoC pipeline … does not yet consume density directly" and replace with a note that loose density (kg/m³) now feeds the DES material catalog/schedule.

- [ ] **Step 3: Commit**

```bash
git add docs/application_architecture.md reference_data/materials.json
git commit -m "docs(A): correct architecture next-step #1, repo paths, materials.json caveat"
```

---

## Self-Review

**Spec coverage:**
- Loader → Task 1 ✓ · density resolver + units → Task 1 ✓ · validation/400 → Tasks 1+4 ✓ · catalog coherence (Y) → Task 2 ✓ · zone refs → Task 2 ✓ · schedule items both paths → Tasks 2+3 ✓ · threading process_site → Task 3 ✓ · referential-integrity + cardinality tests → Tasks 2+5 ✓ · field-level stability → Task 5 ✓ · missing-field fallback → Task 1 (test 6) ✓ · doc + materials.json fixes → Task 6 ✓ · drop Waste_1800 → Task 2 ✓.
- payload_tonnes / swell / fill-factor / per-zone / UI selector → explicitly OUT (Global Constraints) ✓.

**Placeholder scan:** The two structure-dependent spots (test_app harness in Task 4; load-zone nesting in Task 2) are flagged with concrete fallbacks (`_collect_zone_material_refs` walks the tree regardless), not left as "TBD". No "add validation"/"handle edge cases" placeholders.

**Type consistency:** `material` (str, internal name) and `density` (float, kg/m³) used consistently across `process_site` → `create_model`/`create_des_inputs` → `create_operations_structure`/`_create_des_operations` → `create_material_schedule_data`. Catalog key `material_catalog_key(name, density)` and `build_material_properties(name, density)` names match between Tasks 1, 2, 5.
