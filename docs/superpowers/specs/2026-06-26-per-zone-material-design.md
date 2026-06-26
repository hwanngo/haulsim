# Sub-project G — Per-load-zone material

**Date:** 2026-06-26
**Status:** APPROVED by proxy design-review gate (full (a) + 3 additions folded in); ready for writing-plans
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

### 1. Assignment mechanism — (a) config + UI, with the zone-discovery resolution — APPROVED (full (a))

- Backend: export config gains an optional `zone_materials` map keyed by
  **`load_zone_id`** → material name. The existing site-wide `material` is the
  **universal default** for any unmapped zone.
- **Zone-discovery chicken-and-egg (load zones are detected *during* `process_site`,
  so the UI can't know them up front):** populate the per-zone material dropdowns
  from the **most recent successful export's load zones for that site**; before any
  export exists for a site, the per-zone section is **unavailable** and the site-wide
  material applies. Assigning per-zone is a *refine-and-re-export* action. **No new
  detection endpoint.**
- **Unmatched `zone_materials` key (detection-drift handling) — REQUIRED.** Zone ids
  are only stable across exports when detection runs on the **same input + same
  config** (post-D-0 determinism). If the operator changes a detection param (e.g.
  `sample_interval`, `zone_min_stops`) between the discovery export and the refine
  export, detected zone ids can shift, leaving a `zone_materials` key that references
  a zone not present in the current export. Such an **unmatched key → logged warning +
  fall back to the site-wide default**, never silently dropped, never a hard error.
  This is **distinct from an unknown material *value*** (a typo'd material name), which
  stays a hard **400**. Two failure modes, two responses: bad material name = operator
  typo = 400; stale zone id = detection drift = warn + default.
- **Caveat (documented + surfaced in UI):** per-zone assignments are reliable only when
  the refine export uses the **same detection config** as the discovery export;
  changing detection params can shift zone ids. The per-zone dropdown must show a clear
  zone **label** (zone name/id, ideally with a location hint) so the operator knows
  which physical zone they are assigning — not a bare id.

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
- **Unmatched `zone_materials` key → warn + site-default (NOT 400, NOT silent drop).**
  A key for a `load_zone_id` not detected in the current export logs a warning and the
  zone uses the site-wide default; the job still succeeds. (The new gap the proxy
  flagged — test the warning path explicitly.)
- **All-default collapse (byte-identical edge):** `zone_materials` *provided* but every
  value equals the site-wide default → output **byte-identical to the no-map path**
  (catalog collapses to a single entry). Pins that "map present" vs "map absent" never
  diverge when semantically identical, even though the code path differs.
- **Single-material id stability:** the sorted-by-name scheme gives the lone material
  `id: 1`, so the default `copper_ore` path stays byte-identical to A's hardcoded
  `id: 1`. Assert explicitly — this is the backward-compat linchpin.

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
  load zone's assigned material. The zone→material resolver **only consults
  `zone_materials` for zone ids present in the current detection**; an unmatched key is
  logged (warning) and that zone falls back to the site default.
- `app.py`: accept + validate `zone_materials`. Validation is value-only — each map
  value must be a known material name (**unknown → 400 fail-fast** listing valid names).
  Keys are **not** validated against detected zones at request time (zones aren't known
  until `process_site` runs); unmatched keys are handled in the resolver as warn+default.
  Pass the map through to the job.
- Frontend (ExportPanel): per-load-zone material dropdowns sourced from the last
  successful export's zones (per ruling 1); each row shows a clear zone label (name/id +
  location hint), not a bare id; posts `zone_materials` keyed by load_zone_id. Surface
  the same-detection-config caveat near the per-zone section.

## Testing

Backend: per-zone coherence, catalog-cardinality (= distinct assigned), unknown-material
**value** 400, **unmatched-key → warn + site-default (job still succeeds, no 400)**,
**all-default-collapse → byte-identical to no-map path**, **single-material id:1**,
determinism ≥3 runs, backward-compat (no map → byte-identical existing golden),
E-3-xfail-still-trips. New multi-material golden fixture. Frontend: Vitest tests for the
per-zone selectors (from F's stack), including zone-label rendering. gstack: assign two
materials to two zones → export → verify catalog + downloads. Adversarial review + proxy
audit (proxy will look hard at the unmatched-key warning path + all-default byte-identical).

## Definition of done

Per-zone `zone_materials` (config + UI with zone labels), multi-entry catalog with unique
sorted-by-name ids (B-acc-2 closed), per-zone schedule↔catalog↔ref coherence,
unknown-material-value 400, unmatched-key warn+site-default, all-default-collapse
byte-identical, single-material id:1, backward-compat byte-identical, determinism ≥3 runs,
E-3 xfail intact, full suite green, adversarial review + proxy audit pass.
