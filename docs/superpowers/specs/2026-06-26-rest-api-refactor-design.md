# REST API Refactor — Design

**Date:** 2026-06-26
**Status:** Approved (design); pending user spec review → writing-plans
**Branch:** `feat/rest-api-refactor` (off `main`)

## Problem / Goal

The HTTP API (`backend/app.py`) works but deviates from REST conventions and is
hard to maintain:

- **Verb-as-resource** paths: `/api/export`, `/api/import`, `.../download/...`.
- **Action sub-paths** instead of resources/sub-resources: `/status/`, `/events/`, `/download/`.
- **No `Location` header** on the async `202` responses.
- **Maintainability:** `app.py` is a single ~1300-line flat module; the export and
  import flows duplicate near-identical job machinery (status store, SSE, download,
  validation, background runner).

Goal: a **RESTful, resource-oriented** surface and a **modular, DRY** backend, with
**every observable behavior preserved** except the URLs and a new `Location` header.

## Approved decisions (binding)

1. **Resource-named, site-keyed** model. Plural-noun collections; each job is a
   resource at `/{site}` (export) or `/{name}` (import) with `events` and `files`
   sub-resources. The **site/name stays the key** (one job per site) — so the
   existing `409`-on-concurrent-job behavior is preserved. No job-id/uuid registry.
2. **Controllers + DRY.** Split `app.py` into an `api/` package of Litestar
   Controllers over a shared job-machinery module.
3. **Hard cut.** Replace the old routes; update the frontend + tests + docs in the
   same change. No legacy routes / aliases remain (the frontend is the only consumer).

## New endpoint surface

| Method | Path | Replaces | Behavior (preserved) |
|--------|------|----------|----------------------|
| GET | `/api/sites` | same | list sites from DB; `500` on DB failure |
| GET | `/api/materials` | same | materials catalog from `reference_data/materials.json` |
| POST | `/api/exports` | `POST /api/export` | create export job; body `{site_name, config}`; **`202` + `Location: /api/exports/{site_name}`**; `400` validation fail-fast; `409` if a job for that site is already running |
| GET | `/api/exports/{site}` | `GET /api/export/status/{site}` | full job state: `{status, progress, message, files, load_zones, error?}`; `404` if no job for that site |
| GET | `/api/exports/{site}/events` | `GET /api/export/events/{site}` | SSE stream of progress; terminal `completed` event carries `load_zones: [{id,name,hint}]` |
| GET | `/api/exports/{site}/files/{file_type}` | `GET /api/export/download/{site}/{file_type}` | serve artifact; `400` invalid type / job not completed; `404` file missing |
| POST | `/api/imports` | `POST /api/import` | create import job (multipart upload); **`202` + `Location: /api/imports/{name}`**; `400` validation |
| GET | `/api/imports/{name}` | `GET /api/import/status/{name}` | full job state; `404` if none |
| GET | `/api/imports/{name}/events` | `GET /api/import/events/{name}` | SSE progress |
| GET | `/api/imports/{name}/files/{file_type}` | `GET /api/import/download/{name}/{file_type}` | serve artifact |
| GET | `/api/health` | same | liveness |
| GET | `/api/metrics` | same | metrics snapshot from `obs` |

Notes:
- `{site}`/`{name}` are path params (`:str`), URL-encoded by the client (as today).
- The resource `GET /api/exports/{site}` **subsumes** the old `/status/` endpoint —
  its body is the full job state including `status`. (The frontend doesn't poll status
  today — it uses SSE — but the resource GET is the RESTful home for status and is kept.)
- `409` conflict semantics on `POST` are unchanged: a second create for a site whose
  job is `processing`/`running` returns `409`.

## Backend structure

`app.py` becomes a thin assembler. New `backend/api/` package:

```
backend/app.py          app = Litestar(route_handlers=[ExportController, ImportController,
                          SystemController], cors_config=..., on_startup=[_startup])
                        _startup: init_job_store(path) + hydrate status stores (unchanged logic)
backend/api/__init__.py
backend/api/jobs.py      SHARED machinery (single source of truth for both flows):
                          - json_error(payload, status) -> Response               (was _json)
                          - the status stores + lock + set/get status + job_store persistence
                            (export_status/import_status, set_export_status/set_import_status,
                             get_*_status, hydrate, reconcile) — moved verbatim
                          - sse_event_stream(get_status, key) -> async generator    (SSE shape unchanged)
                          - serve_job_file(files, file_type, valid_types) -> Response (download logic)
                          - validation: resolve_material, validate_export_config,
                            validate_zone_materials                                  (moved verbatim)
                          - load_zones summary helpers: from_model / from_des_inputs / pick (moved verbatim)
                          - run_in_background(target, *args) thread glue             (daemon thread, as today)
backend/api/exports.py   ExportController(path="/api/exports"):
                          - post()                 -> create job (validate, 409 guard, 202+Location)
                          - get_state(site)        -> job state / 404
                          - events(site)           -> SSE
                          - files(site, file_type) -> serve_job_file
                          - the process_export background runner (moved from app.py)
backend/api/imports.py   ImportController(path="/api/imports"): symmetric; hosts
                          process_import_and_export runner + upload handling (secure_filename,
                          64MB chunking, 5GB cap, zip validation — moved verbatim)
backend/api/system.py    SystemController: get /api/sites, /api/materials, /api/health, /api/metrics
```

**Module boundaries:** `jobs.py` owns everything both flows share; `exports.py`/`imports.py`
own only their flow-specific glue (config validation wiring, the background runner, the
controller routes); `system.py` owns the stateless read endpoints. `app.py` owns only
wiring (controllers + CORS + startup). No back-edges (controllers import from `jobs`,
not from each other or `app`).

## Behavior-preservation contract (the safety net)

These MUST remain byte/semantics-identical — only URLs + the `Location` header change:

- Status codes: `202` (job accepted), `400` (validation, fail-fast before the thread
  starts), `404` (missing job/file), `409` (concurrent job), `500` (server error).
- Error envelope: `{"error": "<message>"}` (JSON), same messages.
- Validation: numeric-bounds + bool-rejection on export config; `zone_materials`
  unknown material **value** → `400`, stale/unmatched **key** → accepted (`202`,
  runtime warn+default), non-int key → `400`; material resolution + 400 list of valid names.
- SSE event payload shapes (incl. the `completed` event's `load_zones: [{id,name,hint}]`).
- `job_store` persistence of coarse status transitions + startup reconciliation
  (`processing`→`interrupted`).
- Upload safety: `secure_filename`, 64MB chunked reads, 5GB cap, zip validation.
- Generator output: golden + determinism tests untouched (routing doesn't touch them).
- `load_zones` summary is response-only (never serialized into artifacts) — preserved.

## Error handling

Single `json_error(payload, status)` helper in `jobs.py` (the moved `_json`). Controllers
return it for all error paths. A `404` for an unknown job resource is explicit (not a
Litestar default), matching the old `/status` "not found" behavior.

## Frontend changes (lockstep)

- `frontend/src/components/ExportPanel.tsx`: `POST /api/export` → `/api/exports`;
  `EventSource /api/export/events/{site}` → `/api/exports/{site}/events`;
  `/api/export/download/{site}/{type}` → `/api/exports/{site}/files/{type}`. `/api/sites`
  and `/api/materials` unchanged. (Frontend may read the `Location` header but isn't
  required to — it already derives the site key locally.)
- `frontend/src/components/ImportButton.tsx`: `POST /api/import` → `/api/imports`;
  `/api/import/events/{name}` → `/api/imports/{name}/events`;
  `/api/import/download/{name}/{type}` → `/api/imports/{name}/files/{type}`.
- `frontend/src/types.ts`: update any URL-referencing comments. Zod schemas unchanged.

## Tests

- `backend/tests/test_app.py`: update every request URL to the new paths. The behavior
  assertions (status codes, error bodies, isolation via `export_status.clear()`) are
  **unchanged** — they pin the preserved behavior. Add: one assertion that `POST
  /api/exports` returns a `Location` header equal to `/api/exports/{site}`.
- `frontend/src/components/__tests__/ExportPanel.test.tsx`: update the mocked-fetch URL
  matchers (`/api/sites`, `/api/materials`, `/api/exports`, the SSE URL). Assertions unchanged.
- Golden/determinism/zone-material/routing tests: untouched; must stay green
  (167 passed + 1 xfailed) after the refactor.

## Docs

- `README.md` API Endpoints section → new paths.
- `docs/application_architecture.md` §5 API Endpoints → new paths + a short "REST
  conventions" note (resource-oriented, `Location` on `202`, site-keyed). Project
  structure §2 → the new `backend/api/` package.

## Non-goals

- No `/api/v1/` versioning (YAGNI for a single in-house consumer; addable later via a
  router path prefix).
- No job-id/uuid resource model; site/name stays the key; concurrent same-site jobs
  remain disallowed (`409`).
- No auth/login (out of scope).
- No change to generator logic, DES/model output, or the import/export pipelines —
  only the HTTP surface and module layout.

## Definition of done

New resource-oriented endpoints live; `app.py` reduced to wiring over the `api/`
package (Controllers + shared `jobs.py`); old routes gone; frontend + `test_app.py` +
frontend tests updated to the new paths with behavior assertions intact; `Location`
header on both `POST`s; backend suite green (167 passed + 1 xfailed) + frontend
typecheck + Vitest green; golden byte-identical; README + architecture docs updated;
adversarial review + (optional) audit pass.

## Risks / mitigations

- **Behavior drift during the move** → the existing test suite is the net; move shared
  code verbatim into `jobs.py` first (no logic edits), then re-route. Run the full suite
  after each task.
- **SSE/threading subtleties** (daemon threads, status-store locking, job_store) →
  moved verbatim into `jobs.py`; not rewritten.
- **Litestar Controller wiring** (path composition, param typing, Response/Stream types)
  → verify with a smoke test per controller; keep handler bodies identical to today's
  functions.
