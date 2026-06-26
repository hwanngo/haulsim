# Sub-project B — Multi-dump routing (observed-trip-coherent routes)

**Date:** 2026-06-26
**Status:** Design — proxy-approved scope (with conditions), pending spec review
**Part of:** AMT Cycle Workbench hardening (A → D → **B** → C → E)
**Branch:** `feat/multi-dump-routing` (off `main` @ post-D)

## Problem (reframed by exploration — the doc was stale)

The architecture doc's next-step #2 said the generator "forms one route per load
point instead of several." **That is backwards.** `create_routes` already iterates
every load×dump pair and emits all geometrically-valid routes. On seeded
`BhpSpence` it emits **25 routes** (5 load × 5 dump) while haulers observably travel
only **~1 distinct (load,dump) pair** — so ~24 routes are **fabricated-empty**.

This is a **routes ↔ schedule incoherence**: the routes claim 25 active pairs while
the trip-based material schedule reflects ~1 — the same class of bug as A's
catalog/schedule mismatch. Both must be driven by the *same* observed-trip source.

## Goal

Make emitted routes **coherent with observed haulage**: a route exists for a
(load,dump) pair **iff** haulers were observed travelling it. "Several distinct
haul routes per load point" then emerges naturally where the data shows it. Fix the
DES hauler-group numbering so schedule refs map to the semantically-correct hauler
(B-acc-1). Routing-only — `detect_zones` is left unchanged.

## Scope boundary (proxy conditions — binding)

- **B aligns routes to existing trip detection; it does NOT claim that detection is
  accurate.** The 24/25 over-count has two possible causes (zones over-detect OR
  trip analysis under-counts). B faithfully mirrors whatever the observed-trip data
  says. **The accuracy of trip/zone detection is a separate concern routed to E**
  (validation against real GWMReader captures). B must not be read as "fixed the
  productivity picture."
- **No silent drop.** B logs a discrepancy summary per export: zones detected
  (N load / M dump), observed (lz,dz) pairs, routes emitted, and count of zero-trip
  zones. Makes the over-detection signal visible for the future zone-tightening item.
- **Zero-trip zones are kept** in `load_zones`/`dump_zones` (zone detection
  untouched) — they simply have no route. Verified: the model tolerates orphan
  (route-less) zones (`update_zone_settings_for_routes` iterates routes not zones;
  `first_route_id = routes[0] if routes else None`; DES zone conversion is
  route-independent). Downstream-sim tolerance is an E/validation concern.
- **B-acc-2 (catalog `id:1`) is OUT** — moot under single-material-per-export
  (A's design; C only adds a selector, still single). One material → one catalog
  entry → `id:1` correct. Recorded as a standing backlog item gated on a future
  multi-material milestone. **Multi-material-per-zone is NOT pulled into B.**

## Design

### 1. Observed-trip route restriction

`analyze_hauler_trips_from_telemetry(telemetry, load_zones, dump_zones)` already
yields per-machine trips with `(load_zone_id, dump_zone_id)`. In `create_model`
(which has `telemetry_data` + zones), compute the **observed pair set**
`{(lz_id, dz_id)}` and pass it to `create_routes` as an allow-list:

```
create_routes(load_zones, dump_zones, roads, nodes, observed_pairs=None)
```

- `observed_pairs: Optional[Set[Tuple[int, int]]] = None`.
- When provided: emit a route for (lz, dz) **only if** `(lz_id, dz_id) in observed_pairs`
  AND a valid path exists (keep `validate_path_connectivity`; unroutable observed
  pairs dropped with a logged reason).
- When `None` (no telemetry — e.g. a future DB path without trips): fall back to the
  current geometric N×M (**backward-compatible**; preserves behavior for trip-less callers).

`create_model` imports `analyze_hauler_trips_from_telemetry` from
`simgen.operations` (forward DAG edge), computes `observed_pairs`, logs the
discrepancy summary, and threads it into `create_routes`.

### 2. B-acc-1 — DES hauler-group numbering coherence

`_create_des_operations` already accepts `machine_id_to_hauler_group` but the call
in `create_des_inputs` (des.py:860) passes it **as `None`**, so
`create_material_schedule_from_trips` rebuilds the mapping from
`sorted(trips_by_machine.keys())` — a **different numbering basis** than the DES
hauler `id` (assigned in `machines.items()` order by `create_model`). Fix: make the
model's `machine_id_to_hauler_group` available to `create_des_inputs` (it is built in
`create_model`; expose it on the model dict, e.g. `model["_machine_id_to_hauler_group"]`,
or recompute deterministically) and pass it into `_create_des_operations` so
`hauler_group_id` maps to the **semantically-correct** hauler `id`.

**Threading mechanism (proxy must-fix — option (c), shared helper):** extract ONE
helper `build_machine_id_to_hauler_group(machines, machines_with_events=...) ->
Dict[int,int]` (in `simgen/operations.py`) that encodes the hauler→group numbering
rule, and call it from **both** `create_model` (for its hauler id/group assignment)
and `create_des_inputs` (to get the matching mapping for `_create_des_operations`).
One rule, one function, two callers → cannot diverge; zero serialization risk; no
duplicated derivation (duplication is the very bug class B fixes).

> CRITICAL: the rule is **not** `machines.items()` order alone. `create_model`'s
> assignment filters by `machines_with_events` AND skips machines whose `model_name`
> is absent from the machine_list (no spec) — `hauler_id` increments only for
> machines passing both. The helper must reproduce the FULL rule (ordering **and**
> both filters) so the mapping matches the entity the DES schedule's
> `hauler_group_id` should reference (the DES hauler `id`). The implementer must
> first confirm the exact DES hauler-`id` assignment basis and make the helper (and
> both callers) agree with it. **Fallback** (only if `create_model`'s assignment is
> too entangled to cleanly factor): a guarded recompute in `create_des_inputs` that
> reproduces the full rule — accepted ONLY if acceptance test 3 is extended to the
> filter axis (below). The golden (captured after the fix) locks the result.

## Acceptance tests (proxy-mandated — all binding)

1. **Routes ↔ observed-haulage coherence (THE core GREEN test):** the set of
   (lz,dz) pairs in emitted `routes` **equals** the set of observed (lz,dz) trip
   pairs from `analyze_hauler_trips_from_telemetry` — BOTH directions (no fabrication;
   no under-generation of routable observed pairs). This is B's binding, fully-delivered
   charter. *(Revised from the original "routes == schedule" framing: execution found
   the schedule side is broken by a separate pre-existing bug — see below.)*

1b. **Schedule-collapse, `@unittest.expectedFailure` (documented, E-routed):** a
   test asserting the desired end-state `schedule pairs == route pairs`, marked
   expectedFailure with the root cause (capacity-1 cap in
   `create_material_schedule_from_trips` silently dropping every non-first observed
   pair per hauler → 16 route pairs collapse to 1 schedule pair on BhpSpence) and the
   open `num_of_hauler` modeling question. **Not fixed in B** — the correct fix needs
   HaulSim modeling ground truth (per-route entries inflate the simulated fleet; the
   likely-correct form uses `multiple_routes=True`). Routed to **E** (productivity
   accuracy / validation against real captures). Tripwire: when E fixes it, the xfail
   passes unexpectedly → suite goes red → forces marker removal.
2. **No dangling route refs:** every reference *to* a route after restriction —
   hauler `initial_conditions.route_id`, zone route settings, and
   `update_zone_settings_for_routes`/`get_path_entry_exit_nodes` consumers — points
   only to a **retained** route (or a documented `None`).
3. **B-acc-1 semantic correctness (TWO divergence axes):** a fixture asserting
   `hauler_group_id` maps to the **correct** hauler `id` — not merely resolves —
   exercising BOTH: (i) observed-trip key order ≠ `machines.items()` order, AND
   (ii) a machine present in `machines` but **filtered out** (no events / no spec),
   proving the helper's filter is reproduced, not just its ordering. "Refs resolve"
   is insufficient — that was already accidentally true.
4. **Multi-dump fixture:** a constructed input with **≥2 observed dumps from one
   load zone** yields **≥2 distinct routes** from that load zone, each with a
   connected, validated haul + return path.
5. **Backward-compat:** `create_routes(..., observed_pairs=None)` still emits the
   geometric N×M (a unit test on a small zone/road fixture).
6. **Discrepancy summary** is emitted (assert it logs zones/observed-pairs/routes/zero-trip counts).
7. **Strict deterministic golden, captured AFTER B's fixes:** ≥3-run byte-stable
   (D-0 earns this); the committed golden replaces the A-baseline for the changed
   files. The route-count drop (BhpSpence 25 → ~1) is the **intended** delta —
   recorded with per-site before/after counts.

## Testing

- New `backend/tests/test_routing.py`: coherence, no-dangling-refs, B-acc-1
  semantic, multi-dump fixture, backward-compat, discrepancy-summary.
- Regenerate + commit the strict golden (`tests/golden/baseline.json`) AFTER fixes;
  `test_golden.py` continues to gate.
- Full suite + determinism + golden green at every commit.

## Expected delta (stated up front, not discovered at audit)

B intentionally drops route counts from geometric-all to observed-only
(BhpSpence: 25 → ~1; other sites recorded at execution). This is the **intended
outcome**, asserted by the coherence test. Ledger/PR record per-site before/after.

## Out of scope (deferred)

- Accuracy of trip/zone detection (zone over-detection, trip under-count) → **E**
  (validation against real GWMReader captures).
- Multi-material / per-zone material + catalog unique ids (B-acc-2) → future
  multi-material milestone.
- Hauler-to-route assignment beyond the existing `first_route_id` model behavior
  (preserved as-is).

## Definition of done

Routes restricted to observed (lz,dz) trip pairs (geometric N×M fallback when no
trips); B-acc-1 fixed (DES `hauler_group_id` shares the hauler-`id` numbering basis,
semantically asserted); discrepancy summary logged; orphan zones tolerated; routes ↔
schedule coherence + no-dangling-refs + multi-dump fixture + backward-compat tests
green; fresh strict deterministic golden (≥3-run stable) committed; full suite green
per commit; whole-branch adversarial review + proxy audit pass; per-site route-count
delta recorded.
