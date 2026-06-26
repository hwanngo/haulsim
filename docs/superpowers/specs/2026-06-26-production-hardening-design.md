# Sub-project E — Production hardening (final)

**Date:** 2026-06-26
**Status:** Design — proxy-approved (with conditions), pending spec review
**Part of:** AMT Cycle Workbench hardening (A → D → B → C → **E**)
**Branch:** `feat/production-hardening` (off `main` @ post-C)

## Goal

Harden the PoC for production: durable job state, observability, input-validation
hardening, the E-4 routability fix, dead-code cleanup, and an import-path smoke
test. Auth/login is OUT (user exclusion). E-3 (schedule-collapse) stays deferred —
it needs HaulSim modeling ground truth only Hwan can supply.

## Constraints (proxy)

- Full bar: tests, suite green (92 + new, 1 xfailed), **strict golden byte-identical**
  unaffected, whole-branch adversarial review, proxy audit.
- Each item below carries its specific conditions verbatim.

## IN-E items

### 1. Durable job state (DuckDB-backed)

Back `export_status`/`import_status` with a writable DuckDB file
(`OUTPUT_PATH/jobs.duckdb` — the seed is read-only) so status survives restart.
The in-memory dict stays the read/SSE cache; the durable store captures coarse
state. **Four binding conditions:**

- **Thread-safety:** serialize persistence behind a module-level write lock (DuckDB
  is single-writer; exports run in background threads in one granian process). The
  concurrent-write test must actually exercise concurrent transitions (threads).
- **Coarse transitions only:** persist `idle → processing → completed/error`, NOT
  every SSE progress tick (in-memory serves progress; avoid write amplification).
- **Degrade, don't crash:** wrap persistence in try/except; on a locked/corrupt
  `jobs.duckdb`, fall back to in-memory + a logged warning. The durability layer
  failing must never take down the export/import flow.
- **Startup reconciliation (critical):** on startup, mark any job left `processing`
  in the store as `error`/`interrupted` (its thread died on the prior process exit)
  with a clear message. Otherwise the store persists a lie ("processing" forever) —
  worse than the in-memory version that forgot.

Design: a small `backend/job_store.py` — `init_job_store(path)` (create table
`job_status(kind TEXT, key TEXT, status TEXT, progress INT, message TEXT,
files_json TEXT, updated_at TIMESTAMP, PRIMARY KEY(kind,key))`, reconcile stale
`processing`), `persist(kind, key, data)` (upsert, locked, try/except),
`load_all(kind)` (hydrate on startup). `set_export_status`/`set_import_status`
call `persist` on coarse transitions only.

Tests: status survives a simulated restart (persist → new store instance →
load_all sees it); concurrent transitions don't corrupt/deadlock; startup marks a
stale `processing` row as interrupted; persistence failure degrades to in-memory.

### 2. Observability

- One structured JSON logger (`backend/obs.py` or inline): fields request id (where
  available) + site + job id/key + stage + duration. Convert the **key app.py /
  job-path** prints to it (NOT a blanket simgen sweep).
- `GET /api/metrics` (read-only): in-memory counters/timers — import count, export
  count, export duration (total/last), failure count, records processed.

**Binding condition:** logs/metrics must **NEVER leak into the golden output JSON**
(logs → stderr; artifacts unchanged). Re-run the strict golden after — must stay
byte-identical. In-memory counters only (no cross-restart metric persistence — not
gold-plated).

Tests: metrics increment on import/export/failure; a logged line is valid JSON;
golden still byte-identical.

### 3. Input validation hardening

- **E-2:** `validate_material_name` returns `"None"` for a null `name` in the valid
  list — guard so a null/blank name never becomes a selectable/echoed value.
- **C-f2 (backend enforcement):** export config numeric params get sane bounds —
  positive where required, int where required, reject negatives/zero the backend
  currently takes verbatim. **HTTP 400, fail-fast before the job starts** (same
  pattern/place as A's material validation). The frontend f2 nicety stays deferred;
  backend enforcement is the guarantee.

Tests: unknown/blank material handled; out-of-range numeric param → 400 before job;
valid params still 202.

### 4. E-4 — schedule routability check

`create_material_schedule_from_trips` (simgen/operations.py) must not emit a
schedule entry for an observed (lz,dz) pair that has **no valid route** (so the
schedule never references a dropped route). Pass the emitted route pairs (or a
routability predicate) in; skip schedule entries for unroutable pairs (logged).

**Binding condition:** E-4 edits the same function E-3's collapse lives in. After
E-4, **re-confirm the E-3 xfail still FAILS for its documented cause** (capacity-1
collapse) — E-4's filter must not accidentally mask or alter it. The adversarial
review verifies the tripwire still trips for the right reason.

Tests: an observed-but-unroutable pair yields no schedule entry; routable pairs
unaffected; the E-3 xfail still xfails.

### 5. Dead-import cleanup (from D review)

Remove the facade's stale stdlib imports (copy/re/numpy/msgspec/datetime/deque/json
where genuinely unused) + `simgen/db.py` `DB_CONFIG` + `simgen/des.py`
`extract_machine_model`. Pure no-op, **separate commit**, golden byte-identical,
pyflakes clean (no new undefined-name).

### 6. Import-path smoke test (real-capture, structural)

A test that runs the **import path** on the three `sample_data/import_sample_*.zip`
captures and asserts the produced model/des/ledger are **structurally valid** =
schema/shape + **referential integrity** (expected keys present, non-empty where
required, refs resolve) — NOT value-correctness. Deterministic (import path is
post-D-0 deterministic). High value: import is the webapp's primary flow (where
D-0's IMPORTANT-1 bug lived). Requires `GWMReader.exe` (present); skip gracefully
if absent.

## Hand-back prep (fold into E)

- **Doc reconciliation:** update `docs/application_architecture.md` "Concrete next
  steps" — mark A/D/B/C/E done, replace the list with the **deferred-beyond backlog**
  (E-3, real-capture correctness, C polish f1/f3/f4, auth, §11 aspirational) as the
  new forward-looking section. Keep the doc coherent with reality.
- **Surface E-3 prominently:** the hand-back headline is "5/5 implemented + audited;
  ONE decision needs you — E-3's `num_of_hauler`/`multiple_routes` semantics," with
  the two candidate representations + trade-offs.

## Deferred-beyond (documented for Hwan)

- **E-3** (schedule-collapse): needs HaulSim ground truth (`num_of_hauler` ×
  `multiple_routes` composition). xfail tripwire intact; auto-alerts when fixed.
- Real-capture **correctness** validation (numbers right?) — needs ground truth.
- C follow-ups f1 (empty-input desync), f3 (ExportToggle dedup), f4 (Vitest infra).
- Auth/login; §11 aspirational (WebSockets, batch, audit logging, parallel processing).

## Definition of done

Durable job state with all 4 conditions (esp. startup reconciliation +
degrade-not-crash); observability (structured logging + /api/metrics) with goldens
byte-identical; numeric bounds + E-2 as 400 fail-fast; E-4 routability with the
E-3-xfail-still-trips check; dead-import no-op (golden-stable, pyflakes clean);
import smoke test green on 3 zips; architecture doc reconciled; suite green (92 +
new, 1 xfailed); strict determinism intact; adversarial review + proxy audit pass.
