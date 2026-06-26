# Multi-dump Routing (observed-trip-coherent) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make emitted routes coherent with observed haulage (a route exists for a (load,dump) pair iff haulers were observed travelling it), and fix DES hauler-group numbering (B-acc-1) via a single shared helper.

**Architecture:** Add `build_machine_id_to_hauler_group` (one rule, two callers — create_model + create_des_inputs) to fix B-acc-1. Add an `observed_pairs` allow-list to `create_routes`; `create_model` computes observed pairs from `analyze_hauler_trips_from_telemetry`, logs a discrepancy summary, and threads it in. `observed_pairs=None` → geometric N×M (backward-compat).

**Tech Stack:** Python 3.14, pytest/unittest, uv. No new deps.

## Global Constraints

- B INTENTIONALLY changes output (des `hauler_group_id` numbering; route counts drop geometric→observed, e.g. BhpSpence 25→~1). So the strict golden (`backend/tests/golden/baseline.json`) is RECAPTURED in each output-changing commit, AFTER the B-specific correctness tests pass and ≥3-run determinism is reconfirmed. The golden then guards subsequent commits. The B tests (coherence, no-dangling, B-acc-1 semantic, multi-dump) are the correctness proof — not the golden.
- Determinism (D-0) must hold: after every output change, the export must be ≥3-run byte-identical (run `tests/test_determinism.py`).
- Routing-only. `detect_zones` is NOT modified. Zero-trip zones are kept (orphan zones tolerated at generation layer).
- Material is single per export (B-acc-2 / multi-material OUT of scope).
- Test command: `cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/ -q` (currently 76) + `uv run pytest tests/test_golden.py tests/test_determinism.py -v`.
- Per-site route-count delta recorded in `.superpowers/sdd/progress.md` as INTENDED.

---

### Task 1: Shared helper `build_machine_id_to_hauler_group` (no-op refactor)

**Files:**
- Modify: `backend/scripts/simgen/operations.py` (add helper), `backend/scripts/simgen/model.py` (use it)
- Test: `backend/tests/test_routing.py` (create)

**Interfaces:**
- Produces: `build_machine_id_to_hauler_group(machines: Dict[int,Dict], machines_with_events: Optional[Set[int]] = None, model_name_to_machine_list_id: Optional[Dict] = None) -> Dict[int,int]` — encodes the EXACT current rule: iterate `machines.items()`, skip if `machines_with_events is not None and machine_id not in machines_with_events`, skip if the machine's `model_name` (via `extract_machine_model(type_name)`) is not a key in `model_name_to_machine_list_id`, else assign incrementing group id (1-based).

- [ ] **Step 1: Read the exact current rule.** In `model.py`, read the `model_haulers` build loop (the `hauler_id = 1` loop ending with `machine_id_to_hauler_group[machine_id] = hauler_id`) AND the DES hauler-`id` loop in `des.py` (`hauler_id = 1` / `for machine_id, machine_info in machines.items()`). Confirm whether both apply the same filters (events + model-name/spec presence). Document in your report which filters each uses. The helper must reproduce the basis that the DES schedule `hauler_group_id` should reference (the DES hauler `id`).

- [ ] **Step 2: Write the failing test** (`backend/tests/test_routing.py`):

```python
import os, sys, unittest
BACKEND_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
for p in (BACKEND_DIR, os.path.normpath(os.path.join(BACKEND_DIR, "..")), os.path.join(BACKEND_DIR, "scripts")):
    sys.path.insert(0, p)
import simulation_generator as sg  # noqa: E402

class TestHaulerGroupHelper(unittest.TestCase):
    def test_orders_and_filters(self):
        machines = {  # insertion order deliberately NOT sorted by id
            30: {"type_name": "CAT 793F CMD"},
            10: {"type_name": "CAT 793F CMD"},
            20: {"type_name": "CAT 793F CMD"},
        }
        mlist = {"793F": 1}  # all map to a known model
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10, 20, 30}, model_name_to_machine_list_id=mlist)
        # incrementing in machines.items() order (NOT sorted): 30->1, 10->2, 20->3
        self.assertEqual(m, {30: 1, 10: 2, 20: 3})

    def test_skips_filtered_machine(self):
        machines = {10: {"type_name": "CAT 793F CMD"}, 20: {"type_name": "CAT 793F CMD"}}
        mlist = {"793F": 1}
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10}, model_name_to_machine_list_id=mlist)
        self.assertEqual(m, {10: 1})  # 20 filtered out (no events), not assigned
```

(Adjust the expected ordering/filters to match what Step 1 found is the actual DES hauler-id basis. The point: the helper reproduces ordering AND filters exactly.)

- [ ] **Step 3: Run test → FAIL** (`build_machine_id_to_hauler_group` undefined).

- [ ] **Step 4: Implement the helper** in `operations.py` reproducing the exact rule from Step 1; refactor `create_model`'s loop to call it for `machine_id_to_hauler_group` (the loop still builds hauler dicts, but derives the group from the helper to guarantee one source of truth). The model's OUTPUT must not change — verify with the golden.

- [ ] **Step 5: Run** `uv run pytest tests/test_routing.py tests/test_golden.py tests/ -q`. Expected: new tests PASS, golden still byte-identical (no-op refactor), 76+ pass.

- [ ] **Step 6: Commit** `git commit -m "refactor(B): extract build_machine_id_to_hauler_group shared helper (no-op)"`.

---

### Task 2: B-acc-1 — DES schedule uses the correct hauler-group numbering

**Files:**
- Modify: `backend/scripts/simgen/des.py` (`create_des_inputs` → `_create_des_operations` call)
- Test: `backend/tests/test_routing.py`
- Recapture: `backend/tests/golden/baseline.json`

**Interfaces:**
- Consumes: `build_machine_id_to_hauler_group` (Task 1), `machines` + `machines_with_events` (already params of `create_des_inputs`).

- [ ] **Step 1: Write the failing B-acc-1 semantic test** (two divergence axes):

```python
class TestBAcc1SemanticNumbering(unittest.TestCase):
    def test_hauler_group_id_maps_to_correct_hauler(self):
        # Build a small export (or call create_des_inputs directly) where:
        #  (i) machines.items() order != sorted(machine_id) order, AND
        #  (ii) one machine is present but filtered out (no events).
        # Then assert: for each material-schedule item, its hauler_group_id equals
        # the DES hauler `id` of the SAME machine that produced those trips —
        # i.e. group->machine via the helper matches hauler.id->machine.
        # (Construct telemetry so the trip-key order differs from machines order.)
        ...
        # Assert the schedule hauler_group_id resolves to the hauler whose id maps
        # to the trip's machine — not merely "is a valid id".
        self.assertEqual(schedule_group_for_machine, hauler_id_for_machine)
```

Build the fixture concretely (use the golden harness machinery or a minimal `create_des_inputs` call with crafted `machines`, `machines_with_events`, and `telemetry_data`). The assertion must FAIL against current code (where `_create_des_operations` gets `None` → fallback `sorted(trips_by_machine.keys())` numbering) and PASS after the fix.

- [ ] **Step 2: Run → FAIL** (current numbering basis mismatches).

- [ ] **Step 3: Implement.** In `create_des_inputs`, compute `mid_to_group = build_machine_id_to_hauler_group(machines, machines_with_events, model_name_to_machine_list_id)` (derive `model_name_to_machine_list_id` the same way the DES hauler loop does) and pass `machine_id_to_hauler_group=mid_to_group` into the `_create_des_operations(...)` call (des.py ~860, currently omits it).

- [ ] **Step 4: Run** `uv run pytest tests/test_routing.py tests/test_determinism.py -v`. The semantic test PASSES; determinism (3-run) still holds.

- [ ] **Step 5: Recapture golden + verify ≥3-run stable.**
```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend
uv run python -c "import sys,json,tempfile; sys.path[:0]=['.','..','scripts','tests/golden']; import generate_golden as gg; \
d=tempfile.mkdtemp(); gg.export_to(d); open('tests/golden/baseline.json','w').write(json.dumps(gg.read_export(d),sort_keys=True,indent=2))"
uv run pytest tests/test_golden.py tests/test_determinism.py tests/ -q
```
Expected: all green (golden now reflects corrected hauler_group_id numbering).

- [ ] **Step 6: Commit** `git commit -m "fix(B): DES schedule hauler_group_id uses correct hauler-id numbering (B-acc-1)"` (include the recaptured baseline.json).

---

### Task 3: Restrict routes to observed-trip pairs + discrepancy summary

**Files:**
- Modify: `backend/scripts/simgen/routes.py` (`create_routes` gains `observed_pairs`), `backend/scripts/simgen/model.py` (compute observed pairs, log summary, thread)
- Test: `backend/tests/test_routing.py`
- Recapture: `backend/tests/golden/baseline.json`

**Interfaces:**
- Produces: `create_routes(load_zones, dump_zones, roads, nodes, observed_pairs: Optional[Set[Tuple[int,int]]] = None)`.

- [ ] **Step 1: Write failing tests** (coherence + multi-dump + backward-compat + no-dangling):

```python
class TestObservedTripRouting(unittest.TestCase):
    def test_backward_compat_none_yields_geometric(self):
        # 2 load x 2 dump fixture, all pairs routable -> observed_pairs=None -> 4 routes
        routes = sg.create_routes(LZ2, DZ2, ROADS2, NODES2, observed_pairs=None)
        self.assertEqual({(r["load_zone"], r["dump_zone"]) for r in routes}, {(1,1),(1,2),(2,1),(2,2)})

    def test_restricts_to_observed_pairs(self):
        routes = sg.create_routes(LZ2, DZ2, ROADS2, NODES2, observed_pairs={(1,1),(2,2)})
        self.assertEqual({(r["load_zone"], r["dump_zone"]) for r in routes}, {(1,1),(2,2)})

    def test_multi_dump_from_one_load(self):
        # one load zone observed hauling to TWO dumps -> 2 distinct routes from it
        routes = sg.create_routes(LZ2, DZ2, ROADS2, NODES2, observed_pairs={(1,1),(1,2)})
        from_lz1 = [r for r in routes if r["load_zone"] == 1]
        self.assertEqual(len(from_lz1), 2)
        for r in from_lz1:
            self.assertTrue(r.get("haul"))  # connected haul path present
```

(Define LZ2/DZ2/ROADS2/NODES2 minimal fixtures whose pairs are routable. Reuse the structure create_routes expects — load/dump zones with settings.outroad_ids/inroad_ids/outnode_ids/innode_ids, roads with nodes.)

- [ ] **Step 2: Run → FAIL** (`observed_pairs` not a param).

- [ ] **Step 3: Implement.**
  - `create_routes`: add `observed_pairs: Optional[Set[Tuple[int,int]]] = None`. Inside the `for lz: for dz:` loop, `if observed_pairs is not None and (lz_id, dz_id) not in observed_pairs: continue` (before path-finding). Keep all existing validation/skip-on-no-path logic.
  - `create_model`: import `analyze_hauler_trips_from_telemetry` from `simgen.operations`. Before/at the `create_routes(...)` call, if `telemetry_data`: `trips = analyze_hauler_trips_from_telemetry(telemetry_data, load_zones, dump_zones, coordinates_in_meters)`; `observed_pairs = {(t["load_zone_id"], t["dump_zone_id"]) for ts in trips.values() for t in ts}`; else `observed_pairs = None`. Pass `observed_pairs=observed_pairs` to `create_routes`.
  - Log discrepancy summary: `print(f"    Routes: {N} load x {M} dump zones, {len(observed_pairs)} observed pairs, {len(routes)} routes emitted, {zero_trip_zone_count} zero-trip zones")` (compute zero-trip zones = zones not appearing in any observed pair).

- [ ] **Step 4: Coherence test** — assert routes (lz,dz) pair set == material-schedule (lz,dz) pair set on a real export:

```python
class TestRouteScheduleCoherence(unittest.TestCase):
    @unittest.skipUnless(__import__("generate_golden").seed_available(), "seed absent")
    def test_route_pairs_equal_schedule_pairs(self):
        import generate_golden as gg, tempfile
        with tempfile.TemporaryDirectory() as d:
            gg.export_to(d); docs = gg.read_export(d)
        m = docs["model"]
        lz = {z["id"]: z.get("name") for z in m["load_zones"]}
        dz = {z["id"]: z.get("name") for z in m["dump_zones"]}
        route_pairs = {(lz.get(r["load_zone"]), dz.get(r["dump_zone"])) for r in m["routes"]}
        sched = m["operations"]["material_schedules"]["all_material_schedule"][0]["data"]
        sched_pairs = {(it["load_zone"], it["dump_zone"]) for it in sched}
        self.assertEqual(route_pairs, sched_pairs)
```

(If model routes store ids and schedule stores names, map through lz/dz lookups as shown. Adjust to the actual key types — verify by inspecting one export.)

- [ ] **Step 5: No-dangling-refs test** — every `hauler.initial_conditions.route_id` (when not None) and any zone route reference points to a route id present in `model["routes"]`.

- [ ] **Step 6: Run** all routing tests + determinism. Recapture golden (Task 2 Step 5 procedure) — routes now observed-only. Verify ≥3-run stable. Run full suite.

- [ ] **Step 7: Record per-site delta + commit.** Append to `.superpowers/sdd/progress.md`: per-site before(geometric)/after(observed) route counts (run the export on all 3 seeded sites, log counts). Commit `git commit -m "feat(B): restrict routes to observed-trip pairs + discrepancy summary"` (include recaptured baseline.json).

---

### Task 4: Final verification — strict golden ≥3-run + delta recorded

- [ ] **Step 1:** Run `tests/test_determinism.py` (3-run byte-identical) + `tests/test_golden.py` + full suite — all green.
- [ ] **Step 2:** Confirm `.superpowers/sdd/progress.md` records the per-site route-count delta as INTENDED, plus the note "B aligns routes to existing trip detection; trip/zone accuracy is an E concern."
- [ ] **Step 3: Commit** any ledger/doc updates `git commit -m "docs(B): record per-site route-count delta + scope note"`.

---

## Self-Review

**Spec coverage:** observed-trip restriction → Task 3 ✓; B-acc-1 shared helper → Tasks 1-2 ✓; B-acc-1 two-axis semantic test → Tasks 1+2 ✓; coherence invariant → Task 3 Step 4 ✓; no-dangling-refs → Task 3 Step 5 ✓; multi-dump fixture → Task 3 Step 1 ✓; backward-compat → Task 3 Step 1 ✓; discrepancy summary → Task 3 Step 3 ✓; strict golden recapture + ≥3-run + delta → Tasks 2,3,4 ✓; orphan zones kept (no pruning) → not modified, verified ✓; detect_zones untouched ✓; B-acc-2 OUT ✓.

**Placeholder scan:** the fixtures (LZ2/DZ2/ROADS2/NODES2, the B-acc-1 crafted export) are described with exact required shape but not literal-coded — the implementer constructs them against the real `create_routes`/`create_des_inputs` input contracts (Step 1 of each task reads those contracts). This is necessary because the fixtures must match live function signatures; the plan specifies the exact pair-sets/assertions they must produce. Not a "TBD".

**Type consistency:** `observed_pairs: Set[Tuple[int,int]]` (zone ids) consistent across create_routes + create_model. `build_machine_id_to_hauler_group(machines, machines_with_events, model_name_to_machine_list_id) -> Dict[int,int]` consistent across Tasks 1-2.
