# Sub-project C — Export UI (database export screen)

**Date:** 2026-06-26
**Status:** Design — proxy-approved (with 4 must-verifies), pending spec review
**Part of:** AMT Cycle Workbench hardening (A → D → B → **C** → E)
**Branch:** `feat/export-ui` (off `main` @ post-B)

## Problem

The backend export API (`/api/sites`, `/api/export`, `/api/export/events`,
`/api/export/download`) has **no frontend consumer** — `App.tsx` only drives the
import flow via `ImportButton`. Operators cannot run a database export from the UI.

## Goal

Add an Export screen that drives the existing export API end-to-end, designed via
`ui-ux-pro-max` and conforming to the existing Chakra v3 **CAT** design system
(`frontend/src/system.ts`) — no second design language. Plus a small read-only
`GET /api/materials` endpoint so the material selector stays honest against A's
validation.

## Constraints (proxy)

- `ui-ux-pro-max` drives design AND build. Conform to CAT (zero new color tokens).
- Full P3 feature set. Frontend-only against B's backend (must not regress the
  backend suite). LIGHT verification bar (no Vitest): `tsc --noEmit` clean, Zod at
  ALL boundaries, gstack happy + ≥1 error path with screenshots, backend pytest green.

## Backend addition — `GET /api/materials`

Add to `backend/app.py`:
```
@get("/api/materials")
async def get_materials() -> Response:
    mats = MATERIALS.get("materials", []) if MATERIALS else []
    return _json({"materials": [
        {"name": m["name"], "display_name": m.get("display_name", m["name"])}
        for m in mats
    ]})
```
- Derives from the SAME `MATERIALS = load_materials(...)` A already loads (single
  source of truth in code, not a fresh re-read).
- pytest test (`backend/tests/test_app.py` or `test_reference_data.py`):
  `GET /api/materials` returns the 5 materials, each with `name` + `display_name`.

## Frontend design

### Layout — segmented control in `App.tsx`

A two-segment control (**"Import Raw Data"** | **"Export from Database"**) swaps the
card body. The existing import card is mode one; the export panel is mode two. One
cohesive screen (proxy-confirmed preference).

### New component — `frontend/src/components/ExportPanel.tsx`

CAT card mirroring `ImportButton` (EventSource SSE, fetch download, `ExportToggle`,
inline svg icons). Sections:

1. **Site picker** — labeled `<select>` from `GET /api/sites`
   (`{sites:[{site_name, site_short, site_id}]}`). Skeleton while loading; error +
   Retry on fetch failure; empty-state ("No sites available") if `[]`.
2. **Material selector** — labeled `<select>` from `GET /api/materials`. Shows
   `display_name`, posts internal `name`; default `copper_ore`. Loading/error states;
   **if `/api/materials` fails → disable Start + show error** (never silently render
   an empty dropdown). *(Note: default `copper_ore` is A's `DEFAULT_MATERIAL`; a
   future A change could desync — acceptable for now, recorded.)*
3. **Advanced settings** (progressive disclosure, collapsed by default) — the **8
   REAL knobs** `process_site` consumes, each a labeled number input + default +
   helper text:

   | Field | Default (DEFAULT_CONFIG) |
   |-------|--------------------------|
   | `limit` | 100000 |
   | `sample_interval` | 5 |
   | `simplify_epsilon` | 5.0 |
   | `max_node_distance` | 500.0 |
   | `merge_tolerance` | 15.0 |
   | `zone_grid_size` | 10.0 |
   | `zone_min_stops` | 20 |
   | `sim_time` | 480 |

   **MUST-VERIFY #1 (critical):** these are the params `process_site` actually uses.
   `grid_size` and `min_density` are **DEPRECATED/unused** (simulation_generator.py
   :318-319) — **excluded** from the form (the architecture doc's list is stale).
   `exportRequestSchema.config` matches exactly this 8-field shape (+ optional
   `material`). Reconfirm field names/defaults against `DEFAULT_CONFIG` at build time.
4. **Export-type toggles** — reuse `ExportToggle`: **Model**, **Simulation**
   (des_inputs), **Routes Excel**. ≥1 required (mirrors backend 400).
   **MUST-VERIFY #2:** `process_site` genuinely gates generation
   (`if export_model:` :631, `if export_simulation:` :555, `if export_routes_excel:`
   :640) — toggles are real, not decorative. gstack must show deselecting Model →
   no model download offered.
5. **Primary CTA** — "Start Export" (CAT yellow on ink). Disabled when: no site, no
   export type selected, materials failed to load, or a run is in progress. Spinner +
   disabled during submit (anti double-submit).
6. **SSE progress** — on run, `EventSource('/api/export/events/' + site)`; render the
   stage `message` + a progress bar bound to the event `progress` (0-100 int — the
   export SSE provides a real progress value, unlike import). `aria-live="polite"`.
   Handle **409** (export already running) as a clear inline error.
   **MUST-VERIFY #3 (SSE lifecycle):** close the EventSource on **completed**, on
   **error**, AND on unmount (mirror ImportButton: `useEffect` cleanup closes it,
   close-before-new, close-on-completed). gstack network log must show NO reconnect
   spam after the job ends.
7. **Downloads** — on `completed`, download buttons for **model / des_inputs /
   ledger** (reuse the download icon + `fetch('/api/export/download/' + site + '/' +
   type)`), only for the types that were generated. Per-file error handling.

### State machine

`idle → sites-loading → (sites-error | sites-empty | ready) → submitting →
running(SSE) → (completed → downloads | error)`. Mirrors ImportButton's status model.

### CAT conformance

Card border (`line` token), CAT-yellow primary on `ink`, Roboto Condensed headings /
Noto Sans body, 2-4px radii, `muted` helper text, focus rings (index.css unlayered).
**Zero new color tokens.**

### Types / Zod (binding boundary safety)

New schemas in `frontend/src/types.ts`, `safeParse` at every boundary:
- `siteSchema = {site_name, site_short, site_id}`; `sitesResponseSchema = {sites: site[]}`
- `materialSchema = {name, display_name}`; `materialsResponseSchema = {materials: material[]}`
- `exportRequestSchema = {site_name, config: {<8 params>, material?}, export_model,
  export_simulation, export_routes_excel}`
- `exportEventSchema = {status: enum[idle,processing,completed,error], progress: number,
  message: string, files: exportFilesSchema}`
- reuse `exportFilesSchema` for download availability.
`tsc --noEmit` clean; **no `any`**.

## Testing / Verification (LIGHT bar)

- `cd frontend && pnpm tsc --noEmit` clean (or the project's typecheck script).
- Backend: `GET /api/materials` pytest test; full suite green (91 + materials test,
  1 xfailed).
- **gstack end-to-end with screenshots:** happy path (sites load → material dropdown
  populated → configure → Start → SSE progress renders → downloads work) PLUS ≥1
  error/empty path (e.g. unknown-material 400, or export-already-running 409, or a
  materials-fetch failure → proper error state, not a blank screen).

## Out of scope (deferred)

- Vitest + React Testing Library frontend unit-test infra → **backlog** (not now).
- Auth UI. Changes to the export API contract (C is a consumer).
- Marking the material default in the API response (minor; A's default suffices now).

## Definition of done

`GET /api/materials` added (from A's `load_materials`, tested); segmented control +
`ExportPanel` built via `ui-ux-pro-max`, CAT-conformant (zero new tokens), full P3
set; the 8 REAL params (not deprecated grid_size/min_density); export toggles gate
real generation; EventSource closed on completed/error/unmount (no reconnect spam);
Zod at every boundary; `tsc --noEmit` clean; backend suite green; gstack happy + ≥1
error-path screenshots; whole-branch adversarial review + proxy audit pass.
