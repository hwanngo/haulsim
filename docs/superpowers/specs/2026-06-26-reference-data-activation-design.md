# Sub-project A — Activate Reference Data (material density)

**Date:** 2026-06-26
**Status:** Design — approved by stakeholder proxy, pending implementation
**Part of:** AMT Cycle Workbench hardening (sequence A → D → B → C → E)

## Problem

The simulation exporter writes a `density` field into every `des_inputs.json`
material-schedule item using a single hardcoded constant
`DEFAULT_MATERIAL_DENSITY = 1960.19`. Meanwhile `reference_data/materials.json`
ships researched, citable per-material densities (5 materials, each with bank and
loose density, swell %, fill factor) that the pipeline never loads. The result:
the generated simulation always uses one fixed density regardless of the material
being hauled, and the curated reference data is dead weight.

The architecture doc's next-step #1 names a constant `DEFAULT_PAYLOAD_CAPACITY`
that does not exist; the real constant is `DEFAULT_MATERIAL_DENSITY`. That doc
error is corrected as part of this work.

## Goal

Make material density **data-driven from `materials.json`**, selectable per export,
with the existing default path producing byte-stable output except for the intended
density/material fields. Per-truck `payload_tonnes` tonnage math is explicitly
**out of scope** (it is a behavioral change to productivity numbers and earns its
own change later).

## Decisions (from stakeholder proxy memo)

| # | Decision |
|---|----------|
| Material source | Single named default `copper_ore`, fully driven by `materials.json`. Optional `material` key in export config overrides it, validated against the file. No per-load-zone assignment, no site-map file (kept open for later). |
| Units | Preserve the existing **kg/m³** output contract. Load `loose_density_tpm3` and multiply by `1000` at the boundary. Changing the output unit would silently break downstream HaulSim. |
| Bank vs loose | Use `loose_density_tpm3` (trucks haul broken material). Keep `bank_density_tpm3` in the loaded record but unused. Defer `swell_pct` / `fill_factor_pct`. |
| payload_tonnes | Out of scope for A. Density-only. |

## Design

### New: materials reference loader

Add `load_materials(materials_path=None) -> Dict[str, Any]` in
`backend/scripts/simulation_generator.py`, mirroring `load_machines_list`
(resolve path from `REFERENCE_DATA_PATH`, open JSON, return parsed dict; on
missing file return `{}` and log a warning — never raise on absence). Add a
module-level `MATERIALS_PATH` constant next to `MACHINES_LIST_PATH`.

### New: density resolution helper

```
TONNES_PER_M3_TO_KG_PER_M3 = 1000.0
DEFAULT_MATERIAL = "copper_ore"          # must be a real materials.json entry
DEFAULT_MATERIAL_DENSITY = 1960.19       # retained as fallback only

def resolve_material_density(material_name, materials=None) -> float:
    """Return loose density in kg/m³ for the named material from materials.json.
    Falls back to DEFAULT_MATERIAL_DENSITY (logged) if the material or the
    loose_density_tpm3 field is absent."""
```

- Lookup is by the material `name` field (e.g. `"copper_ore"`), case-insensitive.
- `loose_density_tpm3 * TONNES_PER_M3_TO_KG_PER_M3` → kg/m³.
- Missing material or missing field → `DEFAULT_MATERIAL_DENSITY` + a warning log.

### Validation

A small `validate_material_name(material_name, materials) -> str` (or inline in
the API layer) raises `ValueError` with the list of valid material names when an
unknown material is supplied via config. The API converts that to **HTTP 400**.
An omitted material is **not** an error — it uses `DEFAULT_MATERIAL`.

### Threading

`material` flows: **export config → app.py → `process_site(..., material=...)` →
`create_material_schedule_data(..., default_material, default_density)` and the
DES-routes emission path.**

1. `process_site` gains `material: str = DEFAULT_MATERIAL`. It resolves
   `density = resolve_material_density(material, materials)` once (loading
   `materials.json` via `load_materials`, like `machines_list`).
2. The wrapper call at `simulation_generator.py:2671` (currently passing neither)
   passes `default_material=material, default_density=density`.
3. The **hardcoded** DES-routes emission (`simulation_generator.py:~3969`,
   `"material": "Ore"`, `"density": DEFAULT_MATERIAL_DENSITY`) is replaced with the
   resolved `material` / `density`.
4. `app.py` reads `config.get('material')` in both the import+export flow
   (~line 300) and the export flow (~line 396) and passes it to `process_site`;
   unknown material → 400 before the background job starts.

### Material name in output

Each material-schedule item's `material` field becomes the human display name from
`materials.json` (`display_name`, e.g. `"Copper ore"`) — not the internal key —
while density is the resolved kg/m³ value. (Today it is the literal `"Ore"`; this
is an intended, documented change.)

## Data flow (after)

```
export config { material: "iron_ore"? }   (optional; default copper_ore)
        ↓ app.py validates against materials.json → 400 if unknown
process_site(material=...)
        ↓ load_materials() + resolve_material_density() → density_kg_m3
create_material_schedule_data(default_material=display_name, default_density=density_kg_m3)
DES-routes path  → same display_name / density_kg_m3
        ↓
des_inputs.json material items: { "material": "Copper ore", "density": 1600.0, ... }
```

## Testing (pytest, in `backend/tests/`)

New `test_reference_data.py` (or extend `test_simulation_generator.py`):

1. **Loader** — `load_materials` returns the 5 materials; missing file → `{}` + no raise.
2. **Unit conversion** — `resolve_material_density("copper_ore")` == `1600.0`
   (1.6 t/m³ × 1000), i.e. kg/m³, not t/m³.
3. **Default** — omitting material resolves to `copper_ore` loose density.
4. **Override** — `resolve_material_density("iron_ore")` == `2100.0`.
5. **Unknown material** — `validate_material_name("unobtainium", ...)` raises
   `ValueError` listing valid names; API path returns 400.
6. **Missing-field fallback** — a material lacking `loose_density_tpm3` →
   `DEFAULT_MATERIAL_DENSITY`, warning logged.
7. **End-to-end stability** — running the existing generator path with the default
   material changes only the `material`/`density` fields in `des_inputs.json`
   (every item now carries copper-ore loose density in kg/m³); all other output
   bytes unchanged. Assert against an existing golden/fixture export.

Full suite must stay green.

## Documentation updates (same change)

- `docs/application_architecture.md`: fix next-step #1 to reference
  `DEFAULT_MATERIAL_DENSITY` (not `DEFAULT_PAYLOAD_CAPACITY`); update the
  §2 Project Structure `webapp/` prefix to the real repo-root layout
  (`backend/`, `frontend/` at root); note materials.json is now consumed.
- `materials.json` top-level `description` no longer needs the "does not yet
  consume density directly" caveat — update it.

## Out of scope (explicitly deferred)

- Per-load-zone material assignment; site→material map file.
- `swell_pct` / `fill_factor_pct` consumption.
- `payload_tonnes`-driven tonnage math.
- The export UI material selector (built in sub-project C, which renders a dropdown
  over `materials.json` against this already-wired backend — zero backend change).

## Review addendum (stakeholder-proxy must-fixes — APPROVED)

1. **`display_name` fallback** — if a material entry lacks `display_name`, fall
   back to its `name` key (e.g. `"copper_ore"`); never crash, never emit `"Ore"`.
   Covered by a test.
2. **Emission-site completeness** — before editing, run
   `grep -n '"Ore"\|DEFAULT_MATERIAL_DENSITY' simulation_generator.py` and route
   **every** literal emission point through the resolved values. The binding
   criterion is "every material item carries the correct density," not "two sites."
3. **Golden fixture** — if no golden `des_inputs.json` fixture exists, generating
   one is part of this work. The stability assertion is **field-level** (all keys
   byte-equal except `material`/`density`), never skipped for a missing fixture.
4. **Keep the fallback constant** — retain `DEFAULT_MATERIAL_DENSITY = 1960.19` as
   the documented fallback; cover the missing-field path (test #6). Do not delete it.

## Revision 2 — material-catalog coherence (SUPERSEDES display_name; APPROVED)

Investigation during planning found a 3-part material referential web in
`des_inputs.json`, already internally inconsistent today:

- **Catalog** `material_properties` (`simulation_generator.py:4594`):
  `{"Ore_1700": {id:1, material:"Ore", density:1700}, "Waste_1800": {...}}` —
  keyed `"<name>_<density>"`. `Waste_1800` is referenced by **nothing** (dead).
- **Load-zone refs** (`:4036`): `"material": ["Ore_1700"]` → the catalog **key**.
  Dump zones carry **no** material field.
- **Schedule items** (`:2520/2631/3968`): `material:"Ore"`, `density:1960.19` —
  uses the **name** and a density that disagrees with the catalog (1700).

**Ruling: (Y) full coherence — catalog is the single source of truth.** And this
**reverses the display_name decision**: use the internal `name` (`"copper_ore"`),
not `display_name`, everywhere a value participates in a join, because the existing
invariant is *key prefix == material name* and `"Copper ore"` (space) would break
key parsing and the join when HaulSim semantics are unknown.

Final output shape for the default (single) material:

```
material_properties: { "copper_ore_1600": { "id":1, "material":"copper_ore", "density":1600.0 } }
load_zone.material:  ["copper_ore_1600"]          # every load zone → the one key
schedule item:       { "material":"copper_ore", "density":1600.0, ... }
```

- Key helper: `material_catalog_key(name, density) -> f"{name}_{int(density)}"`.
- `build_material_properties(name, density) -> {key: {id:1, material:name, density:density}}`.
- Emit **only** the chosen material's single entry; drop hardcoded `Waste_1800`;
  repoint all load-zone refs at the single key. No `display_name` in output.

**Stability allow-list widens** to ALL material-referential fields: catalog
keys+entries, load-zone `material` refs, schedule `material`/`density`. Everything
else in `des_inputs.json` stays byte-stable.

**Added tests (supersede the display_name-fallback test, which is dropped):**
- *Referential integrity:* every load-zone `material` ref resolves to an existing
  `material_properties` key; every schedule item's `material` equals its catalog
  entry's `material`; densities agree across schedule and catalog.
- *Catalog cardinality:* one chosen material → exactly one catalog entry, no orphan
  `Waste`, no dangling zone refs.

## Definition of done

`materials.json` loaded via a typed accessor; `DEFAULT_MATERIAL_DENSITY` replaced
by a `materials.json`-derived lookup (loose density × 1000, kg/m³) keyed on a
configurable `material` (default `copper_ore`, override via export config,
validated with a clear 400 on unknown); every `des_inputs.json` material item
carries the correct per-material density and display name; the default path is
byte-stable except the intended fields; pytest covers loader, conversion,
default, override, unknown-material error, and missing-field fallback; full suite
green; the architecture doc and materials.json caveat corrected.
