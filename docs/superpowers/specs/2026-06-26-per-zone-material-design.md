# Sub-project G — Per-load-zone material

**Date:** 2026-06-26
**Status:** Draft — proxy rulings captured; pending F merge + proxy design review
**Part of:** AMT Cycle Workbench follow-ons (after A–E). Branch: `feat/per-zone-material` (off `main` post-F)

## Problem / Goal

A's design shipped a single site-wide `material` (default `copper_ore`, one
`material_properties` catalog entry, hardcoded `id: 1`). Real sites haul different
materials from different load zones. G lets each **load zone** carry its own
material — operator-assigned (telemetry has no material signal) — producing a
multi-entry catalog with coherent per-zone references. This also closes **B-acc-2**
(unique catalog ids). Density is well-defined per material in `materials.json`, so
**no HaulSim ground truth is needed** (unlike E-3).

## Proxy design rulings (binding)

### 1. Assignment mechanism — (a) config + UI, with the zone-discovery resolution

- Backend: export config gains an optional `zone_materials` map keyed by
  **`load_zone_id`** → material name. The existing site-wide `material` is the
  **universal default** for any unmapped zone.
- **Zone-discovery chicken-and-egg (load zones are detected *during* `process_site`,
  so the UI can't know them up front):** populate the per-zone material dropdowns
  from the **most recent successful export's load zones for that site**; before any
  export exists for a site, the per-zone section is **unavailable** and the site-wide
  material applies. Assigning per-zone is a *refine-and-re-export* action. **No new
  detection endpoint.** _(This UX is the main item for the design-review gate to
  confirm; fallback if judged too clunky: ship the backend `zone_materials` map +
  defer the per-zone UI — but the proxy leans full (a).)_

### 2. Catalog ids (closes B-acc-2)

- Catalog key: `f"{name}_{int(density)}"` (name in the key guarantees uniqueness even
  if two materials round to the same int density).
- `id = 1..N`, **stable by sorted material name** (load-bearing: keeps ids
  deterministic so D-0's determinism survives multi-material).
- Each load-zone ref = its material's catalog key.

### 3. Backward-compat (REQUIRED)

No `zone_materials` given → **exactly today's behavior**: single material, one catalog
entry, **byte-identical existing golden**. The multi-material path gets its own new
fixture/golden. (Same discipline as B's `observed_pairs=None`.)

### 4. Coherence invariants (the tests that matter)

- Every load-zone `material` ref resolves to a `material_properties` entry.
- Each catalog entry's `density` = its material's `loose_density_tpm3 × 1000`.
- Dump zones still carry **no** material field (unchanged).
- **Per-zone schedule coherence (key new test):** for a load zone assigned material X,
  the schedule entries for trips from that zone carry X's material name + density and
  reference X's catalog key — the schedule↔catalog↔zone-ref web holds *per material*.
- **Catalog = exactly the distinct assigned materials** (no orphan entry for an
  unassigned material; no missing entry for an assigned one).
- **Determinism:** multi-material output byte-identical across ≥3 runs (ids sorted by name).
- **Unknown material in `zone_materials` → HTTP 400 fail-fast** before job start,
  listing valid names (consistent with A; each map value validated).

### 5. Scope fence + E-3 interaction

- Per-**load**-zone material only. Does NOT fix E-3 (schedule-collapse stays `xfail`).
  No per-truck tonnage.
- **Interaction:** G layers material onto whatever schedule entries are emitted; E-3's
  collapse still drops multi-route haulers' pairs. G's per-zone coherence test runs on
  the **emitted (post-collapse)** entries and must stay green despite the collapse —
  a collapsed entry still carries the correct material for its load zone. After G,
  re-confirm the **E-3 xfail still trips for its documented cause** (as done for E-4).

## Design (implementation shape)

- `simgen` density/catalog layer (loaders): a `build_material_properties` that takes a
  set/list of (material) and emits N catalog entries (sorted by name, unique ids/keys);
  a resolver mapping each load zone → its material (from `zone_materials`, else the
  site default) → catalog key.
- `create_model` / `create_des_inputs`: thread the per-zone material map; set each DES
  load zone's `material` ref to its key; build the multi-entry catalog. Schedule
  (`create_material_schedule_from_trips`): each emitted item's material/density = the
  load zone's assigned material.
- `app.py`: accept + validate `zone_materials` (unknown → 400 fail-fast); pass through.
- Frontend (ExportPanel): per-load-zone material dropdowns sourced from the last
  successful export's zones (per ruling 1); posts `zone_materials` keyed by load_zone_id.

## Testing

Backend: per-zone coherence, catalog-cardinality (= distinct assigned), unknown-material
400, determinism ≥3 runs, backward-compat (no map → byte-identical existing golden),
E-3-xfail-still-trips. New multi-material golden fixture. Frontend: Vitest tests for the
per-zone selectors (from F's stack). gstack: assign two materials to two zones → export →
verify catalog + downloads. Adversarial review + proxy audit.

## Definition of done

Per-zone `zone_materials` (config + UI), multi-entry catalog with unique sorted-by-name
ids (B-acc-2 closed), per-zone schedule↔catalog↔ref coherence, unknown-material 400,
backward-compat byte-identical, determinism ≥3 runs, E-3 xfail intact, full suite green,
adversarial review + proxy audit pass.
