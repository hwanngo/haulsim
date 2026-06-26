# Production Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Harden the PoC: durable job state, observability, input validation, E-4 routability, dead-code cleanup, import smoke test, doc reconciliation. Auth OUT; E-3 deferred.

**Architecture:** A writable `OUTPUT_PATH/jobs.duckdb` backs the in-memory status dicts (durable across restart). A structured JSON logger + `/api/metrics`. Backend numeric/material 400 fail-fast. E-4 filters unroutable pairs from the schedule. Import smoke test on sample zips.

**Tech Stack:** Python 3.14, Litestar, DuckDB, pytest, uv.

## Global Constraints

- Suite green at every commit (currently 92 passed + 1 xfailed). **Strict golden byte-identical** must hold (re-run `tests/test_golden.py` + `tests/test_determinism.py` after any change that could touch output).
- Logs/metrics NEVER leak into the golden JSON artifacts (logs → stderr).
- Numeric/material validation → HTTP 400 fail-fast BEFORE job start (same pattern as A's `_resolve_material`).
- E-4 must NOT mask the E-3 xfail — after E-4, the E-3 xfail must still xfail for its documented (capacity-1 collapse) cause.
- Test command: `cd backend && uv run pytest tests/ -q`; golden gate `uv run pytest tests/test_golden.py tests/test_determinism.py -v`.

---

### Task 1: Durable job state (`backend/job_store.py`)

**Files:** Create `backend/job_store.py`; modify `backend/app.py`; test `backend/tests/test_job_store.py`.

**Interfaces (Produces):**
- `init_job_store(path) -> None` (create table if absent; reconcile stale `processing` → `interrupted`)
- `persist(kind: str, key: str, data: dict) -> None` (locked upsert; try/except degrade)
- `load_all(kind: str) -> dict[str, dict]` (hydrate)
- table `job_status(kind TEXT, key TEXT, status TEXT, progress INT, message TEXT, files_json TEXT, updated_at TIMESTAMP, PRIMARY KEY(kind, key))`

- [ ] **Step 1: Write failing tests** (`test_job_store.py`): (a) persist then a NEW store instance load_all sees the row; (b) `init_job_store` marks a pre-existing `processing` row as `interrupted`; (c) concurrent transitions from 2 threads don't raise/corrupt (use threads + a barrier); (d) persistence on a bad path degrades (no raise). Use a temp `jobs.duckdb`.
- [ ] **Step 2: Run → FAIL** (module missing).
- [ ] **Step 3: Implement `job_store.py`** — a single `duckdb.connect(path)` (writable) guarded by a module `threading.Lock`; `persist` upserts `INSERT ... ON CONFLICT (kind,key) DO UPDATE`; all DB ops in try/except logging a warning on failure (degrade); `init_job_store` creates the table and runs `UPDATE job_status SET status='interrupted', message='Process restarted; job orphaned' WHERE status='processing'`; `load_all` selects by kind → `{key: {status,progress,message,files}}` (files from JSON).
- [ ] **Step 4: Wire into app.py.** `set_export_status`/`set_import_status`: keep the in-memory `_store_status`; ALSO call `job_store.persist(kind, key, data)` ONLY on coarse transitions (status in `{processing, completed, error, interrupted}` — NOT on a pure progress-tick where status is unchanged; simplest: persist whenever `status` changes vs the cached entry, skip if only `progress` changed). On app startup (module load / Litestar on_startup), `init_job_store(OUTPUT_PATH/jobs.duckdb)` then hydrate `export_status`/`import_status` from `load_all`. Wrap startup in try/except (degrade to in-memory-only).
- [ ] **Step 5: Run** full suite + golden + determinism. All green; golden byte-identical (job state doesn't touch export artifacts).
- [ ] **Step 6: Commit** `feat(E): durable DuckDB job state (restart-survival + startup reconciliation)`.

---

### Task 2: Observability — structured logging + /api/metrics

**Files:** Create `backend/obs.py`; modify `backend/app.py`; test `backend/tests/test_obs.py`.

- [ ] **Step 1: Write failing tests:** (a) `/api/metrics` returns JSON with keys `import_count, export_count, export_failures, export_duration_last, records_processed` (>=0); (b) after a (mocked) export, `export_count` increments; (c) a log call emits valid JSON to stderr with the expected fields. (TestClient for the endpoint; capture logging for the JSON-line test.)
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement `obs.py`** — a `logging` logger with a JSON formatter (`{ts, level, event, site, job, stage, duration_ms, ...}`) writing to stderr; a thread-safe `metrics` counter object (`incr(name)`, `observe(name, value)`, `snapshot() -> dict`). In `app.py`: add `@get("/api/metrics")` returning `metrics.snapshot()`; increment counters in the export/import job paths (start, complete, fail) and convert the KEY job-path prints (start/complete/error lines in `process_export`/`process_import_and_export`) to structured `log.info(...)`. Do NOT touch simgen prints.
- [ ] **Step 4: Run** suite + golden + determinism. **Golden MUST stay byte-identical** (logs go to stderr, not artifacts) — verify.
- [ ] **Step 5: Commit** `feat(E): structured JSON logging + /api/metrics`.

---

### Task 3: Input-validation hardening (400 fail-fast)

**Files:** modify `backend/scripts/simgen/loaders.py` (E-2), `backend/app.py` (C-f2 bounds); test `backend/tests/test_app.py` + `test_reference_data.py`.

- [ ] **Step 1: Write failing tests:** (a) E-2 — `validate_material_name` with a materials list containing a null/blank `name` does not surface `"None"`/blank as valid (it's skipped or raises cleanly); (b) C-f2 — `POST /api/export` with `config.limit = -5` (or `sample_interval = 0`) returns **400** BEFORE the job starts (patch threading.Thread to assert it's never started); valid params still 202.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** E-2: in `validate_material_name`/`_material_entries`, skip entries whose `name` is falsy; ensure the valid-names list excludes null/blank. C-f2: in `export_files` (app.py), after reading config, validate the numeric params (limit > 0 int, sample_interval > 0 int, simplify_epsilon > 0, max_node_distance > 0, merge_tolerance >= 0, zone_grid_size > 0, zone_min_stops >= 1 int, sim_time > 0) → `_json({"error": "..."}, 400)` before `thread.start()`. A small `_validate_export_config(config) -> (ok, error_response)` helper (mirror `_resolve_material`).
- [ ] **Step 4: Run** suite green. **Confirm the existing 92 tests + the omitted/unknown-material tests still pass** (don't over-constrain — verify defaults pass).
- [ ] **Step 5: Commit** `fix(E): backend numeric-param bounds (400 fail-fast) + material null-name guard`.

---

### Task 4: E-4 — schedule routability check

**Files:** modify `backend/scripts/simgen/operations.py` (+ caller in `des.py`/`model.py` to pass route pairs); test `backend/tests/test_routing.py`.

- [ ] **Step 1: Write failing test:** an observed (lz,dz) pair with NO route (not in the emitted route pairs) produces NO material-schedule entry for it; routable observed pairs still get entries.
- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement.** Pass the set of emitted route (lz,dz) pairs (by name or id, consistent with the schedule key) into `create_material_schedule_from_trips` (via `create_material_schedule_data` / `create_operations_structure` / the des+model callers); when building schedule items, skip any `(group, lz, dz)` whose `(lz,dz)` is not a routable/emitted pair (logged). Keep backward-compat: if no route-pair set is provided (None), behave as today.
- [ ] **Step 4: Run** suite. **CRITICAL: confirm the E-3 xfail STILL xfails for its documented cause** — run `tests/test_routing.py::TestRouteScheduleCoherence -v` and verify it's still `xfailed` (the capacity-1 collapse, not masked by E-4). Recapture golden if route/schedule output legitimately changes (record the delta); verify 3-run determinism.
- [ ] **Step 5: Commit** `fix(E): schedule omits entries for unroutable observed pairs (E-4)`.

---

### Task 5: Dead-import cleanup (no-op)

**Files:** modify `backend/scripts/simulation_generator.py`, `backend/scripts/simgen/db.py`, `backend/scripts/simgen/des.py`.

- [ ] **Step 1:** Remove the facade's genuinely-unused stdlib imports (verify each with a grep that the name is not referenced in the facade body) + `db.py` `DB_CONFIG` (keep `DUCKDB_PATH`) + `des.py` `extract_machine_model` (unused import).
- [ ] **Step 2:** `cd backend && uv run --with pyflakes python -m pyflakes scripts/simgen/*.py scripts/simulation_generator.py` — zero undefined-name (F821); fewer unused-import warnings.
- [ ] **Step 3:** Run suite + golden + determinism — **byte-identical** (pure no-op). 
- [ ] **Step 4: Commit** `chore(E): remove dead imports (no-op, golden-stable)`.

---

### Task 6: Import-path smoke test

**Files:** Create `backend/tests/test_import_smoke.py`.

- [ ] **Step 1: Implement** a test that, for each `sample_data/import_sample_{ESC,SPE,TJH}.zip`, runs the import path (parse + convert + process_site with `coordinates_in_meters=True`) and asserts the produced model/des/ledger are STRUCTURALLY valid: expected top-level keys present (`nodes`, `roads`, `load_zones`, `dump_zones`, `routes`, `operations` in model; `material_properties`, `haulers`, `routes` in des; events in ledger), non-empty where required, and referential integrity (every load-zone material ref resolves to a `material_properties` key; schedule `hauler_group_id` resolves). NOT value-correctness. `@unittest.skipUnless` the GWMReader executable exists. Deterministic.
- [ ] **Step 2: Run** the smoke test — green on all 3 zips (or skips if GWMReader absent).
- [ ] **Step 3: Commit** `test(E): import-path structural smoke test on sample captures`.

---

### Task 7: Architecture doc reconciliation + hand-back prep

**Files:** modify `docs/application_architecture.md`.

- [ ] **Step 1:** Update §"Concrete next steps": mark items 1-5 (A reference data, D cleanup/decompose, B routing, C export UI, E hardening) as DONE with one-line outcomes; replace the list with the **deferred-beyond backlog** (E-3 schedule-collapse [needs HaulSim ground truth], real-capture correctness validation, C polish f1/f3/f4, auth/RBAC, §11 aspirational) as the new forward-looking section. Add a short "Production hardening (E)" note: durable job state, observability/metrics, validation. Fix any remaining stale `webapp/` path references.
- [ ] **Step 2: Commit** `docs(E): reconcile architecture next-steps with delivered A-E + deferred backlog`.

---

## Self-Review

**Spec coverage:** durable state (4 conditions) → Task 1 ✓; observability + golden-stable → Task 2 ✓; E-2 + C-f2 400 fail-fast → Task 3 ✓; E-4 + E-3-xfail-still-trips → Task 4 ✓; dead-import no-op → Task 5 ✓; import smoke (structural + refs) → Task 6 ✓; doc reconcile + hand-back → Task 7 ✓; E-3 deferred (untouched, xfail intact) ✓; auth OUT ✓.

**Placeholder scan:** numeric bound values (limit>0, sample_interval>0, etc.) are concrete in Task 3 Step 3; the smoke test's required-keys list is concrete in Task 6. No TBD.

**Type consistency:** `persist(kind,key,data)`/`load_all(kind)`/`init_job_store(path)` consistent Tasks 1; `metrics.snapshot()`/`incr`/`observe` consistent Task 2.
