# REST API Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the verb-based HTTP API with a resource-oriented one (plural collections, `{site}`/`{name}` job resources with `events`/`files` sub-resources, `Location` on `202`) and split the flat 1284-line `app.py` into a modular `backend/api/` package (Controllers over a shared `jobs.py`), preserving every observable behavior except the URLs.

**Architecture:** Move shared job machinery (status stores, SSE, validation, file/error helpers, `load_zones` summary, DB-backed `job_store` wiring) verbatim into `backend/api/jobs.py`. Each flow becomes a Litestar `Controller` (`ExportController`, `ImportController`, `SystemController`) hosting its routes + background runner, importing shared code from `jobs`. `app.py` shrinks to wiring (controllers + CORS + startup). The frontend (`ExportPanel.tsx`, `ImportButton.tsx`), `test_app.py`, the frontend Vitest, and the docs move to the new URLs in lockstep. The existing test suite is the safety net.

**Tech Stack:** Python 3.14, Litestar (ASGI) + granian, DuckDB, uv, pytest (backend); React 19 + TypeScript + Vite + Chakra UI v3, pnpm, Zod, Vitest (frontend).

## Global Constraints

- Branch: `feat/rest-api-refactor` — already checked out. Do NOT switch.
- Working dir root: `/Users/admin/Personal/MPC_Digital_Twin`; backend `…/backend`, frontend `…/frontend`.
- **Behavior preserved exactly** except URLs + the new `Location` header: same status codes (`202`/`400`/`404`/`409`/`500`), same `{"error": "<message>"}` JSON envelope and messages, same SSE event payload shapes (incl. the `completed` event's `load_zones: [{id,name,hint}]`), same `job_store` persistence + startup reconciliation, same upload safety (`secure_filename`, 64MB chunked reads, 5GB cap, zip validation), same gzipped artifacts.
- **Suite stays green after every task:** `cd backend && uv run pytest tests/ -q` → **167 passed + 1 xfailed**. Golden/determinism byte-identical (`tests/test_golden.py tests/test_determinism.py`). Frontend: `cd frontend && pnpm typecheck && pnpm test` → clean + green.
- **New endpoint surface (verbatim from spec):**
  - `GET /api/sites`, `GET /api/materials`, `GET /api/health`, `GET /api/metrics` — unchanged paths.
  - `POST /api/exports` → `202` + `Location: /api/exports/{site}`; `GET /api/exports/{site}`; `GET /api/exports/{site}/events`; `GET /api/exports/{site}/files/{file_type}`.
  - `POST /api/imports` → `202` + `Location: /api/imports/{name}`; `GET /api/imports/{name}`; `GET /api/imports/{name}/events`; `GET /api/imports/{name}/files/{file_type}`.
- **Hard cut:** no legacy routes remain at the end.
- DRY, YAGNI, TDD, frequent commits. Move verbatim; do NOT rewrite logic.
- Spec: `docs/superpowers/specs/2026-06-26-rest-api-refactor-design.md`.
- Report file: `.superpowers/sdd/task-rest-report.md`.

---

## File Structure

**Created:**
- `backend/api/__init__.py` — package marker.
- `backend/api/jobs.py` — shared layer: config constants, status stores + SSE pub/sub, validation, file/error helpers, `load_zones` summary helpers, `job_store` wiring, plus two new DRY helpers (`sse_response`, `serve_job_file`).
- `backend/api/exports.py` — `ExportController` + `process_export` runner.
- `backend/api/imports.py` — `ImportController` + `process_import_and_export` + `_extract_and_parse`.
- `backend/api/system.py` — `SystemController` (sites, materials, health, metrics).

**Modified:**
- `backend/app.py` — reduced to imports + `Litestar([...controllers...], cors, startup)` + the `__main__` granian entrypoint.
- `backend/tests/test_app.py` — request URLs → new paths; status-store / `threading` patch targets → new modules; add a `Location`-header assertion.
- `frontend/src/components/ExportPanel.tsx`, `frontend/src/components/ImportButton.tsx` — fetch/EventSource URLs → new paths.
- `frontend/src/components/__tests__/ExportPanel.test.tsx` — mocked-fetch URL matchers → new paths.
- `frontend/src/types.ts` — URL-referencing comments.
- `README.md`, `docs/application_architecture.md` — API paths + structure.

---

### Task 1: Extract shared `backend/api/jobs.py` (verbatim move, same URLs)

**Files:**
- Create: `backend/api/__init__.py`, `backend/api/jobs.py`
- Modify: `backend/app.py` (move shared code out, re-import it back)

**Interfaces:**
- Produces (importable from `backend.api.jobs`): the config constants `OUTPUT_DIR`, `REFERENCE_DATA_PATH`, `TEMP_DIR`, `MATERIALS`; the stores `export_status`, `import_status`, `sse_subscribers`, `_status_lock`, `MAX_STATUS_ENTRIES`; functions `get_export_status`, `set_export_status`, `get_import_status`, `set_import_status`, `_store_status`, `_notify_sse`, `_remove_subscriber`; helpers `json_error`, `file_response`, `HttpError`; validation `resolve_material`, `validate_zone_materials`, `validate_export_config`; `load_zones` helpers `load_zones_summary_from_des_inputs`, `load_zones_summary_from_model`, `pick_load_zones_summary`; and two NEW helpers `sse_response`, `serve_job_file` (defined below).
- Consumes: `backend.job_store`, `backend.obs`, `backend.core.db_config` paths.

**This task changes NO routes and NO behavior.** `app.py` keeps registering the same 12 handlers at the same URLs; it just imports their building blocks from `jobs`. Suite stays at 167+1xfail.

- [ ] **Step 1: Create the package marker**

```bash
mkdir -p backend/api && touch backend/api/__init__.py
```

- [ ] **Step 2: Create `backend/api/jobs.py` by MOVING the shared blocks verbatim from `app.py`**

Move these regions from `backend/app.py` into `backend/api/jobs.py` **unchanged** (copy the code exactly; only the leading underscores on the public-ish names are dropped per the rename map below):

1. The config the shared layer needs — from the top-of-file block: `OUTPUT_DIR` (app.py:81), `REFERENCE_DATA_PATH`/`MATERIALS_PATH`/`MATERIALS` (app.py:111-112), `TEMP_DIR` (from the `db_config` import). Add the imports `jobs.py` needs at its top: `import os, json, asyncio` plus `from queue import Queue, Empty`, `from litestar import Response`, `from litestar.enums import MediaType`, `from litestar.response import ServerSentEvent`, `import backend.job_store as job_store`, and the materials loader + paths from `backend.core.db_config`.
2. Validation helpers verbatim: `_resolve_material` (115-130), `_validate_zone_materials` (131-158), `_validate_export_config` (222-260).
3. `load_zones` helpers verbatim: `_load_zones_summary_from_des_inputs` (159-185), `_load_zones_summary_from_model` (186-208), `_pick_load_zones_summary` (209-221).
4. Status/SSE infra verbatim: the `export_status`/`import_status`/`sse_subscribers` dicts + the `job_store` startup block (262-279), `_status_lock`/`MAX_STATUS_ENTRIES` (257-259), `_store_status` (282-289), `get_export_status` (291-299), `set_export_status` (302-322), `get_import_status` (325-333), `set_import_status` (336-349), `_notify_sse` (352-370).
5. HTTP helpers verbatim: `_HttpError` (665-672), `_json` (674-676), `_file_response` (679-703), `_remove_subscriber` (706-708).

**Rename map (apply on move, for a clean public API):** `_json`→`json_error`, `_file_response`→`file_response`, `_HttpError`→`HttpError`, `_resolve_material`→`resolve_material`, `_validate_zone_materials`→`validate_zone_materials`, `_validate_export_config`→`validate_export_config`, `_load_zones_summary_from_des_inputs`→`load_zones_summary_from_des_inputs`, `_load_zones_summary_from_model`→`load_zones_summary_from_model`, `_pick_load_zones_summary`→`pick_load_zones_summary`. Keep `export_status`, `import_status`, `sse_subscribers`, `set_export_status`, `get_export_status`, `set_import_status`, `get_import_status`, `_store_status`, `_notify_sse`, `_remove_subscriber`, `_status_lock`, `MAX_STATUS_ENTRIES` names as-is.

- [ ] **Step 3: Add the two NEW DRY helpers to `backend/api/jobs.py`**

These factor the two identical SSE generators and the two near-identical download handlers into one each. Append to `jobs.py`:

```python
def sse_response(event_type: str, site_name: str) -> ServerSentEvent:
    """Shared SSE stream for export/import progress. `event_type` is 'export' or
    'import'. Emits the current status immediately, then streams queue events until
    a terminal ('completed'/'error') status. Mirrors the prior per-flow generators."""
    get_status = get_export_status if event_type == "export" else get_import_status

    async def event_stream():
        q = Queue()
        key = f"{event_type}:{site_name}"
        sse_subscribers.setdefault(key, []).append(q)
        current = get_status(site_name)
        yield json.dumps(current)
        if current.get("status") in ("completed", "error"):
            _remove_subscriber(key, q)
            return
        try:
            while True:
                try:
                    data = await asyncio.to_thread(q.get, True, 1.0)
                except Empty:
                    continue
                yield data
                if json.loads(data).get("status") in ("completed", "error"):
                    break
        finally:
            _remove_subscriber(key, q)

    return ServerSentEvent(event_stream())


def serve_job_file(status: dict, file_type: str, valid_types: list) -> Response:
    """Shared download handler for export/import artifacts. Validates the file type,
    that the job completed, and that the file exists, then serves + deletes it.
    Returns json_error(...) on any failure (same statuses/messages as before)."""
    if file_type not in valid_types:
        return json_error({"error": f"Invalid file type. Must be one of: {valid_types}"}, 400)
    if status.get("status") != "completed":
        return json_error({"error": "Export not completed"}, 400)
    filename = status.get("files", {}).get(file_type)
    if not filename:
        return json_error({"error": f"File {file_type} not found"}, 404)
    file_path = os.path.join(OUTPUT_DIR, filename)
    if not os.path.exists(file_path):
        return json_error({"error": "File not found on server"}, 404)
    return file_response(file_path, filename)
```

- [ ] **Step 4: Rewire `backend/app.py` to import the moved names**

Delete the moved blocks from `app.py`. Near the top of `app.py` (after the existing imports), add:

```python
from backend.api.jobs import (
    OUTPUT_DIR, REFERENCE_DATA_PATH, TEMP_DIR, MATERIALS,
    export_status, import_status, sse_subscribers, _status_lock, MAX_STATUS_ENTRIES,
    get_export_status, set_export_status, get_import_status, set_import_status,
    _store_status, _notify_sse, _remove_subscriber,
    json_error, file_response, HttpError,
    resolve_material, validate_zone_materials, validate_export_config,
    load_zones_summary_from_des_inputs, load_zones_summary_from_model, pick_load_zones_summary,
    sse_response, serve_job_file,
)
```

Update the remaining `app.py` handler/runner bodies to call the renamed names (`_json`→`json_error`, `_file_response`→`file_response`, `_resolve_material`→`resolve_material`, `_validate_export_config`→`validate_export_config`, `_validate_zone_materials`→`validate_zone_materials`, `_pick_load_zones_summary`→`pick_load_zones_summary`, `_HttpError`→`HttpError`). Routes and URLs are UNCHANGED in this task.

- [ ] **Step 5: Run the full backend suite + golden gate**

```bash
cd backend && uv run pytest tests/ -q
cd backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: 167 passed + 1 xfailed; golden byte-identical. (The tests still hit the old URLs and reference `app_module.export_status` / `app_module.set_export_status`, which resolve because `app.py` re-imports them.)

- [ ] **Step 6: Commit**

```bash
git add backend/api/__init__.py backend/api/jobs.py backend/app.py
git commit -m "refactor(api): extract shared jobs.py (verbatim move, same routes)"
```

---

### Task 2: ExportController (new resource paths + Location)

**Files:**
- Create: `backend/api/exports.py`
- Modify: `backend/app.py` (remove export handlers + `process_export`; register `ExportController`), `backend/tests/test_app.py` (export-test URLs + patch targets)

**Interfaces:**
- Consumes from `jobs`: `set_export_status`, `get_export_status`, `resolve_material`, `validate_export_config`, `validate_zone_materials`, `json_error`, `sse_response`, `serve_job_file`, `pick_load_zones_summary`, `OUTPUT_DIR`.
- Produces: `ExportController` (Litestar Controller) registered in `app.py`.

- [ ] **Step 1: Create `backend/api/exports.py` with `ExportController` + the runner**

Move `process_export` (app.py:536-660) into `exports.py` **verbatim** (it already calls `set_export_status`, `pick_load_zones_summary`, etc., now imported from `jobs`). Then define the controller, moving each handler body verbatim and only changing the route paths to be controller-relative + the new `Location` header on POST:

```python
import threading
from typing import Annotated, Any, Dict
from litestar import Controller, Response, get, post
from litestar.params import Parameter
from litestar.response import ServerSentEvent

from backend.api.jobs import (
    set_export_status, get_export_status, resolve_material,
    validate_export_config, validate_zone_materials, json_error,
    sse_response, serve_job_file,
)
# ... plus whatever process_export needs (get_connection, simulation_generator, etc.)

_EXPORT_FILE_TYPES = ["model", "des_inputs", "ledger", "routes_excel"]


# process_export(...) moved here verbatim from app.py:536-660


class ExportController(Controller):
    path = "/api/exports"

    @post()
    async def create(self, data: Dict[str, Any]) -> Response:
        # body moved verbatim from export_files (app.py:741-835), EXCEPT the final
        # 202 return gains a Location header:
        #   return Response(content={...}, media_type=MediaType.JSON, status_code=202,
        #                   headers={"Location": f"/api/exports/{site_name}"})
        ...

    @get("/{site_name:str}")
    async def state(self, site_name: Annotated[str, Parameter()]) -> Response:
        return json_error(get_export_status(site_name), 200)  # body identical to old /status

    @get("/{site_name:str}/events")
    async def events(self, site_name: Annotated[str, Parameter()]) -> ServerSentEvent:
        return sse_response("export", site_name)

    @get("/{site_name:str}/files/{file_type:str}")
    async def files(self, site_name: Annotated[str, Parameter()],
                    file_type: Annotated[str, Parameter()]) -> Response:
        return serve_job_file(get_export_status(site_name), file_type, _EXPORT_FILE_TYPES)
```

The `create` body is the verbatim `export_files` body (validation, `409` guard, the synchronous `set_export_status(..., "processing", ...)` before returning, the `threading.Thread(target=process_export, ...)` spawn). Only the final success `Response` adds `headers={"Location": f"/api/exports/{site_name}"}` and keeps `status_code=202`. The `409`/`400` paths are unchanged.

- [ ] **Step 2: Remove export handlers + `process_export` from `app.py`; register the controller**

Delete `export_files`, `get_export_status_endpoint`, `export_events_sse`, `download_file` (app.py:740-903) and `process_export` (536-660) from `app.py`. In the `Litestar(route_handlers=[...])` list, replace those four standalone handlers with `ExportController` (import it: `from backend.api.exports import ExportController`).

- [ ] **Step 3: Update the export tests in `backend/tests/test_app.py`**

Change every export request URL to the new paths and re-point patch targets:
- `client.post("/api/export", json=...)` → `client.post("/api/exports", json=...)` (in `TestExportNumericParamValidation`, `TestZoneMaterialsValidation`, `TestExportBoolParamRejection`, and any other export POST).
- `mock.patch.object(app_module.threading, "Thread", ...)` → `mock.patch.object(__import__("backend.api.exports", fromlist=["threading"]).threading, "Thread", ...)` — i.e. patch `backend.api.exports.threading.Thread` (the runner's Thread now lives there). Simplest: `import backend.api.exports as exports_module` at the top of the test file and patch `exports_module.threading`.
- `app_module.export_status.clear()` / `app_module.set_export_status(...)` → `app_module.export_status` still resolves (app.py re-imports it from jobs in Task 1) — keep using `app_module.export_status`, OR point to `jobs_module.export_status`. **Use `import backend.api.jobs as jobs_module` and reference `jobs_module.export_status` / `jobs_module.set_export_status` / `jobs_module.get_export_status`** for clarity (these are the canonical home now).
- Add one assertion in a known-good export POST test: `self.assertEqual(resp.headers.get("Location"), "/api/exports/TestSite")` for a `202` response.

- [ ] **Step 4: Run the suite + golden**

```bash
cd backend && uv run pytest tests/ -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: 167 passed + 1 xfailed (the new Location assertion adds no net count if folded into an existing test; if added as a new test method, 168 — update this number accordingly and keep it consistent through later tasks); golden byte-identical.

- [ ] **Step 5: Commit**

```bash
git add backend/api/exports.py backend/app.py backend/tests/test_app.py
git commit -m "refactor(api): ExportController at /api/exports (resource paths + Location)"
```

---

### Task 3: ImportController (new resource paths + Location)

**Files:**
- Create: `backend/api/imports.py`
- Modify: `backend/app.py` (remove import handlers + runners; register `ImportController`), `backend/tests/test_app.py` (import-test URLs + patch targets)

**Interfaces:**
- Consumes from `jobs`: `set_import_status`, `get_import_status`, `json_error`, `HttpError`, `sse_response`, `serve_job_file`, `TEMP_DIR`, `OUTPUT_DIR`.
- Produces: `ImportController` registered in `app.py`.

- [ ] **Step 1: Create `backend/api/imports.py` with `ImportController` + runners**

Move `process_import_and_export` (app.py:373-535) and `_extract_and_parse` (904-987) into `imports.py` **verbatim**. Define the controller mirroring `ExportController`:

```python
class ImportController(Controller):
    path = "/api/imports"

    @post()
    async def create(self, request: Request) -> Response:
        # verbatim import_files body (app.py:989-1165): upload, secure_filename, 64MB
        # chunking, 5GB cap, zip validation, set_import_status("processing"), spawn
        # threading.Thread(target=process_import_and_export, ...). The 202 success
        # Response gains headers={"Location": f"/api/imports/{base_name}"} where
        # base_name is the import key already computed in the body.
        ...

    @get("/{site_name:str}")
    async def state(self, site_name: Annotated[str, Parameter()]) -> Response:
        return json_error(get_import_status(site_name), 200)

    @get("/{site_name:str}/events")
    async def events(self, site_name: Annotated[str, Parameter()]) -> ServerSentEvent:
        return sse_response("import", site_name)

    @get("/{site_name:str}/files/{file_type:str}")
    async def files(self, site_name: Annotated[str, Parameter()],
                    file_type: Annotated[str, Parameter()]) -> Response:
        return serve_job_file(get_import_status(site_name), file_type, _IMPORT_FILE_TYPES)
```

Set `_IMPORT_FILE_TYPES` to the exact list the old `download_imported_file` validated against (read app.py:1206-1239 and copy it verbatim). The `{site_name}` path param keeps that name for a verbatim body move even though the import key is the upload base name (the Location header uses the body's existing base-name variable).

- [ ] **Step 2: Remove import handlers + runners from `app.py`; register the controller**

Delete `import_files`, `get_import_status_endpoint`, `import_events_sse`, `download_imported_file` (app.py:988-1239), `process_import_and_export` (373-535), `_extract_and_parse` (904-987). Replace those four standalone handlers in the `route_handlers` list with `ImportController` (`from backend.api.imports import ImportController`).

- [ ] **Step 3: Update import tests in `backend/tests/test_app.py`**

- Any import POST URL `"/api/import"` → `"/api/imports"`; status/events/download URLs → new paths.
- Re-point any `threading` patch for the import runner to `backend.api.imports.threading`.
- The import smoke test (structural zip → export) updates its POST URL to `/api/imports`; behavior assertions unchanged.

- [ ] **Step 4: Run suite + golden**

```bash
cd backend && uv run pytest tests/ -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: same green count as end of Task 2; golden byte-identical.

- [ ] **Step 5: Commit**

```bash
git add backend/api/imports.py backend/app.py backend/tests/test_app.py
git commit -m "refactor(api): ImportController at /api/imports (resource paths + Location)"
```

---

### Task 4: SystemController (sites, materials, health, metrics)

**Files:**
- Create: `backend/api/system.py`
- Modify: `backend/app.py` (remove the four read handlers; register `SystemController`)

**Interfaces:**
- Consumes from `jobs`: `MATERIALS`, `json_error`. Plus direct imports of `get_connection`/`fetch_sites` (from the DB module the old `get_sites` used) and `obs` (for metrics).
- Produces: `SystemController` registered in `app.py`. **Paths unchanged** (`/api/sites`, `/api/materials`, `/api/health`, `/api/metrics`).

- [ ] **Step 1: Create `backend/api/system.py`**

```python
from litestar import Controller, Response, get
from backend.api.jobs import MATERIALS, json_error
import backend.obs as obs
# + the same get_connection / fetch_sites imports app.py used for get_sites


class SystemController(Controller):
    path = "/api"

    @get("/materials")
    async def materials(self) -> Response:
        ...   # verbatim get_materials body (app.py:712-718)

    @get("/sites")
    async def sites(self) -> Response:
        ...   # verbatim get_sites body (app.py:722-739)

    @get("/health")
    async def health(self) -> Response:
        ...   # verbatim health_check body (app.py:1241-1245)

    @get("/metrics")
    async def metrics(self) -> Response:
        ...   # verbatim get_metrics body (app.py:1247-1251)
```

(Controller `path="/api"` + relative `/materials` etc. preserves the exact public paths.)

- [ ] **Step 2: Remove the four read handlers from `app.py`; register `SystemController`**

Delete `get_materials`, `get_sites`, `health_check`, `get_metrics`. Replace them in the `route_handlers` list with `SystemController` (`from backend.api.system import SystemController`).

- [ ] **Step 3: Run suite + golden**

```bash
cd backend && uv run pytest tests/ -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: same green count; golden byte-identical. (`TestMaterialsEndpoint` hits `/api/materials`, unchanged — must still pass.)

- [ ] **Step 4: Commit**

```bash
git add backend/api/system.py backend/app.py
git commit -m "refactor(api): SystemController (sites/materials/health/metrics)"
```

---

### Task 5: Reduce `app.py` to wiring

**Files:**
- Modify: `backend/app.py`

**Interfaces:**
- Consumes: the three controllers. Produces: the `app` Litestar instance + `__main__` granian entrypoint (unchanged).

- [ ] **Step 1: Trim `app.py` to imports + assembly**

After Tasks 1-4, `app.py` should contain only: the module imports it still needs, the three controller imports, the `Litestar(...)` assembly, and the `__main__` granian block. Confirm the `route_handlers` list is exactly:

```python
app = Litestar(
    route_handlers=[ExportController, ImportController, SystemController],
    cors_config=CORSConfig(allow_origins=_cors_origins),
)
```

Remove any now-unused imports/leftover helpers from `app.py` (anything no longer referenced after the moves). Keep `_cors_origins` where it is defined (move it to the assembly area if needed). The `job_store` startup init now lives in `jobs.py` (it runs on import of `jobs`, which `app.py` triggers transitively) — confirm it is NOT duplicated in `app.py`.

- [ ] **Step 2: Verify no dead code / unused imports**

```bash
cd backend && uv run python -c "import app"   # imports cleanly, runs job_store init once
cd backend && uv run pyflakes app.py || true  # no undefined names / unused imports
```
Expected: clean import; pyflakes reports nothing meaningful (resolve any unused-import it flags).

- [ ] **Step 3: Run full suite + golden**

```bash
cd backend && uv run pytest tests/ -q && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```
Expected: same green count; golden byte-identical.

- [ ] **Step 4: Commit**

```bash
git add backend/app.py
git commit -m "refactor(api): reduce app.py to controller wiring"
```

---

### Task 6: Frontend URL updates

**Files:**
- Modify: `frontend/src/components/ExportPanel.tsx`, `frontend/src/components/ImportButton.tsx`, `frontend/src/types.ts`

**Interfaces:**
- Consumes: the new backend routes. Produces: a frontend that calls the new URLs.

- [ ] **Step 1: ExportPanel.tsx**

- `fetch('/api/export', { method: 'POST', ... })` (line ~361) → `fetch('/api/exports', ...)`.
- `new EventSource(\`/api/export/events/${encodeURIComponent(siteName)}\`)` (line ~281) → `\`/api/exports/${encodeURIComponent(siteName)}/events\``.
- `\`/api/export/download/${encodeURIComponent(selectedSite)}/${fileType}\`` (line ~408) → `\`/api/exports/${encodeURIComponent(selectedSite)}/files/${fileType}\``.
- `/api/sites` (196) and `/api/materials` (231) unchanged.

- [ ] **Step 2: ImportButton.tsx**

- `xhr.open('POST', '/api/import')` (line ~241) → `xhr.open('POST', '/api/imports')`.
- `new EventSource(\`/api/import/events/${encodeURIComponent(baseName)}\`)` (line ~83) → `\`/api/imports/${encodeURIComponent(baseName)}/events\``.
- `\`/api/import/download/${encodeURIComponent(importBaseName)}/${fileType}\`` (line ~136) → `\`/api/imports/${encodeURIComponent(importBaseName)}/files/${fileType}\``.

- [ ] **Step 3: types.ts comments**

Update the header comment referencing `/api/import` (types.ts:1,17) to the new paths.

- [ ] **Step 4: Typecheck**

```bash
cd frontend && pnpm typecheck
```
Expected: exit 0.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/components/ExportPanel.tsx frontend/src/components/ImportButton.tsx frontend/src/types.ts
git commit -m "refactor(api): frontend calls the new resource URLs"
```

---

### Task 7: Frontend test URL updates

**Files:**
- Modify: `frontend/src/components/__tests__/ExportPanel.test.tsx`

**Interfaces:**
- Consumes: the updated ExportPanel. Produces: green Vitest at the new URLs.

- [ ] **Step 1: Update mocked-fetch URL matchers**

The mock `fetch` impl branches on `u.includes('/api/...')`. Update the export branch: `u.includes('/api/export')` still matches `/api/exports` (substring), so the existing export-POST mock keeps working — but make it explicit and correct: ensure the POST mock matches `/api/exports` and the SSE/`load_zones` test path still resolves. `/api/sites` and `/api/materials` matchers unchanged. Verify the comment at line ~248 ("POST /api/export → 202") is updated to `/api/exports`.

- [ ] **Step 2: Run typecheck + tests**

```bash
cd frontend && pnpm typecheck && pnpm test
```
Expected: typecheck clean; all Vitest tests pass (same count as before — 8).

- [ ] **Step 3: Commit**

```bash
git add frontend/src/components/__tests__/ExportPanel.test.tsx
git commit -m "test(api): frontend tests target the new resource URLs"
```

---

### Task 8: Docs

**Files:**
- Modify: `README.md`, `docs/application_architecture.md`

**Interfaces:**
- Consumes: the final API surface. Produces: docs matching it.

- [ ] **Step 1: README API Endpoints**

Replace the endpoint list with the new paths (the table from the spec). Note the `Location` header on the two `POST`s.

- [ ] **Step 2: architecture doc**

- §5 API Endpoints → new paths; add a short "REST conventions" note (resource-oriented; plural collections; `{site}`/`{name}` job resources with `events`/`files` sub-resources; `Location` on `202`; site-keyed with `409` on concurrent jobs).
- §2 Project Structure → add the `backend/api/` package (`jobs.py`, `exports.py`, `imports.py`, `system.py`) and note `app.py` is now thin wiring.

- [ ] **Step 3: Commit**

```bash
git add README.md docs/application_architecture.md
git commit -m "docs(api): document the resource-oriented API + api/ package"
```

---

### Task 9: Report

- [ ] **Step 1:** Write `.superpowers/sdd/task-rest-report.md`: status, commit hashes (`git log --oneline`), final test counts (backend 167+1xfail or +1 if a new Location test method was added; frontend typecheck + 8 Vitest), golden byte-identical confirmation, and a note that the live app surface is coherent only at branch completion (intra-branch tasks flip backend then frontend).

---

## Self-Review

**Spec coverage:**

| Spec requirement | Task |
|---|---|
| `POST /api/exports` + Location | T2 |
| `GET /api/exports/{site}` (subsumes /status) | T2 |
| `GET /api/exports/{site}/events` (SSE) | T2 (via `sse_response`, T1) |
| `GET /api/exports/{site}/files/{type}` | T2 (via `serve_job_file`, T1) |
| `POST /api/imports` + Location | T3 |
| import state/events/files | T3 |
| sites/materials/health/metrics unchanged | T4 |
| Controllers + shared `jobs.py` (DRY) | T1–T5 |
| Behavior preserved (codes, envelope, SSE, job_store, uploads) | verbatim moves; suite-green gate every task |
| Hard cut (no legacy routes) | T2–T5 remove old handlers |
| Frontend new URLs | T6 |
| Tests new URLs (behavior intact) | T2/T3 (backend), T7 (frontend) |
| Docs | T8 |

**Placeholder scan:** verbatim-move steps cite exact source line ranges + destinations; new code (`sse_response`, `serve_job_file`, controller skeletons, app wiring, URL diffs) is given in full. The controller `create`/upload bodies are explicitly "verbatim from app.py:NNN-NNN with only the Location header added" — the implementer copies the named region.

**Type/name consistency:** the rename map (T1) is applied once; later tasks consume the renamed `jobs` names (`json_error`, `serve_job_file`, `sse_response`, `validate_export_config`, etc.) consistently. Controller paths compose to the exact spec URLs (`path="/api/exports"` + `@get("/{site_name:str}/events")` → `/api/exports/{site}/events`; `SystemController path="/api"` + `@get("/sites")` → `/api/sites`).
