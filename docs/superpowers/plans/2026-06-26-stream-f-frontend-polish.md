# Stream F — Frontend Polish + Backend Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Polish the AMT Cycle Workbench frontend (extract shared component, fix UX bug, add test infra) and harden the backend export config validation (reject boolean values for numeric params).

**Architecture:** Four atomic items executed in order on branch `feat/frontend-polish`. Item 1 is a pure structural refactor (no behavior change). Item 2 fixes a silent-stale-value UX bug in a number input. Item 3 adds a one-line guard in `_validate_export_config` and a new backend test. Item 4 wires up Vitest + RTL with a minimal deterministic test suite. Each item ends with its own `pnpm typecheck` or `uv run pytest` verification and its own commit.

**Tech Stack:** React 19 + TypeScript (strict), Chakra UI v3, Vite 8, pnpm; Python 3 + Litestar, uv, pytest; Vitest + @testing-library/react for frontend tests.

## Global Constraints

- Branch: `feat/frontend-polish` — checked out, do NOT switch.
- Working directory root: `/Users/admin/Personal/MPC_Digital_Twin`
- Frontend: `/Users/admin/Personal/MPC_Digital_Twin/frontend`
- Backend: `/Users/admin/Personal/MPC_Digital_Twin/backend`
- All TypeScript must pass `cd frontend && pnpm typecheck` (tsc --noEmit strict mode).
- All backend tests must pass: golden count = 138 passed + 1 xfailed before Item 3; +1 new test after Item 3.
- Golden / determinism tests (`tests/test_golden.py`, `tests/test_determinism.py`) must remain byte-identical green.
- No gstack runs — the controller handles visual verification separately.
- Commits must follow the exact messages specified per item.
- Report file: `/Users/admin/Personal/MPC_Digital_Twin/.superpowers/sdd/task-f-report.md`

---

## File Structure

**Created:**
- `frontend/src/components/ExportToggle.tsx` — shared toggle component (extracted from ImportButton + ExportPanel)
- `frontend/src/test/setup.ts` — Vitest setup file (imports @testing-library/jest-dom)
- `frontend/src/components/__tests__/ExportPanel.test.tsx` — Vitest + RTL tests for ExportPanel and ExportToggle

**Modified:**
- `frontend/src/components/ImportButton.tsx` — remove local ExportToggle definition + interface; add import
- `frontend/src/components/ExportPanel.tsx` — remove local ExportToggle definition + interface; add import; fix numeric input empty-state
- `frontend/vite.config.ts` — add `test` block (jsdom environment, setupFiles)
- `frontend/package.json` — add vitest devDeps + `"test": "vitest run"` script
- `backend/app.py` — add bool guard before isinstance check in `_validate_export_config`
- `backend/tests/test_app.py` — add `TestExportBoolParamRejection` class

---

### Task 1: Extract shared ExportToggle component (Item 1 — C-f3)

**Files:**
- Create: `frontend/src/components/ExportToggle.tsx`
- Modify: `frontend/src/components/ImportButton.tsx:37-79`
- Modify: `frontend/src/components/ExportPanel.tsx:125-213`

**Interfaces:**
- Consumes: nothing from other tasks
- Produces: `ExportToggle` default-exported from `ExportToggle.tsx`, with props `{ icon: IconFn, label: string, desc: string, checked: boolean, disabled: boolean, onToggle: () => void }`

- [ ] **Step 1: Create `ExportToggle.tsx` with the EXACT component body from ImportButton.tsx**

Create `/Users/admin/Personal/MPC_Digital_Twin/frontend/src/components/ExportToggle.tsx`:

```tsx
import type { KeyboardEvent, ReactElement } from 'react'
import { Box, Flex, Text } from '@chakra-ui/react'

type IconProps = { size?: number }
export type IconFn = (p?: IconProps) => ReactElement

export interface ExportToggleProps {
  icon: IconFn
  label: string
  desc: string
  checked: boolean
  disabled: boolean
  onToggle: () => void
}

export default function ExportToggle({ icon, label, desc, checked, disabled, onToggle }: ExportToggleProps) {
  return (
    <Box
      role="switch" aria-checked={checked} aria-disabled={disabled} aria-label={`${label}: ${desc}`}
      tabIndex={disabled ? -1 : 0}
      onClick={() => { if (!disabled) onToggle() }}
      onKeyDown={(e: KeyboardEvent) => { if (!disabled && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onToggle() } }}
      display="flex" alignItems="center" justifyContent="space-between" gap="3"
      w="full" textAlign="left" p="3" borderRadius="md" borderWidth="1px"
      transition="background 0.15s, border-color 0.15s, opacity 0.15s" cursor={disabled ? 'not-allowed' : 'pointer'} opacity={disabled ? 0.6 : 1}
      bg={checked ? 'rgba(255,205,17,0.10)' : 'white'}
      borderColor={checked ? 'cat.yellowEdge' : 'line'}
      _hover={disabled ? {} : { borderColor: checked ? 'cat.yellowEdge' : 'blackAlpha.400' }}
      _focusVisible={{ outline: '2px solid', outlineColor: 'link', outlineOffset: '1px' }}
    >
      <Flex align="center" gap="3" minW="0">
        <Flex align="center" justify="center" h="9" w="9" flexShrink="0" borderRadius="md"
          bg={checked ? 'cat.yellow' : 'line'} color={checked ? 'ink' : 'muted'}>
          {icon({ size: 18 })}
        </Flex>
        <Box minW="0">
          <Text fontFamily="heading" fontWeight="700" fontSize="md" lineHeight="1.2" color="ink">{label}</Text>
          <Text fontSize="sm" color="muted" truncate>{desc}</Text>
        </Box>
      </Flex>
      {/* Visual switch (state mirrors aria-checked on the parent). */}
      <Box position="relative" h="6" w="11" flexShrink="0" borderRadius="full" transition="background 0.15s"
        bg={checked ? 'cat.yellow' : 'line'}>
        <Box position="absolute" top="2px" left={checked ? '22px' : '2px'} h="5" w="5" borderRadius="full"
          bg="white" borderWidth="1px" borderColor="line" transition="left 0.15s" />
      </Box>
    </Box>
  )
}
```

**Note on IconFn type:** Both ImportButton.tsx and ExportPanel.tsx define `type IconFn = (p?: IconProps) => ReactElement` locally. We export it from ExportToggle.tsx. Each file already has its own local `IconFn` type that is structurally identical — TypeScript duck-typing means passing them to the shared component works without an explicit import. However, to keep it clean, both ImportButton and ExportPanel should import `IconFn` from ExportToggle or keep their own structural alias (both are fine under strict mode since they're structurally identical). The safest approach: import `ExportToggle` (and only `ExportToggle`) from `./ExportToggle` in each file, since each file already defines a local `IconFn` that's structurally identical to the exported one — TypeScript will accept it without complaint.

- [ ] **Step 2: Remove the local ExportToggle interface + function from ImportButton.tsx, add import**

In `/Users/admin/Personal/MPC_Digital_Twin/frontend/src/components/ImportButton.tsx`:

Remove lines 37–79 (the `interface ExportToggleProps { ... }` block and the `function ExportToggle(...)` block).

Add this import at the top of the file (after the existing imports):

```tsx
import ExportToggle from './ExportToggle'
```

The `type KeyboardEvent` import is still needed in ImportButton for the dropzone `onKeyDown` handler — keep it.

- [ ] **Step 3: Remove the local ExportToggle interface + function from ExportPanel.tsx, add import**

In `/Users/admin/Personal/MPC_Digital_Twin/frontend/src/components/ExportPanel.tsx`:

Remove lines 125–213 (the `// ExportToggle — reused pattern…` comment block, `interface ExportToggleProps { ... }`, and `function ExportToggle(...)` through to the closing `}`).

Add this import at the top of the file (after the existing imports):

```tsx
import ExportToggle from './ExportToggle'
```

The `type KeyboardEvent` import in ExportPanel.tsx is **not** used elsewhere in the file after removing ExportToggle — check whether `KeyboardEvent` appears anywhere else (it does not in the current source). Remove it from the import if it becomes unused (TypeScript strict mode will flag unused imports at `noUnusedLocals: true`).

- [ ] **Step 4: Run typecheck**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm typecheck
```

Expected: exit 0, no errors.

- [ ] **Step 5: Commit**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin
git add frontend/src/components/ExportToggle.tsx \
        frontend/src/components/ImportButton.tsx \
        frontend/src/components/ExportPanel.tsx
git commit -m "refactor(F): extract shared ExportToggle component (no-op)"
```

---

### Task 2: Numeric input empty-state UX fix (Item 2 — C-f1)

**Files:**
- Modify: `frontend/src/components/ExportPanel.tsx` — `configField` helper function

**Interfaces:**
- Consumes: `DEFAULT_CONFIG` constant (already in ExportPanel.tsx at ~line 219), `ExportConfig` type (from types.ts)
- Produces: updated `configField` that resets to `DEFAULT_CONFIG[key]` when input is cleared

The bug is in the `onChange` handler of the `configField` helper (around line 541–545 in the original, now slightly shifted after Task 1 removed the ExportToggle block):

```tsx
onChange={(e) => {
  const val = isInt ? parseInt(e.target.value, 10) : parseFloat(e.target.value)
  if (!isNaN(val)) setConfig((prev) => ({ ...prev, [key]: val }))
}}
```

When the user clears the field, `e.target.value` is `""`, `parseInt("")` is `NaN`, so the `!isNaN` guard blocks the state update. The displayed field shows blank but `config[key]` still holds the old value. On export submit, the stale value is sent.

Fix: when `e.target.value` is empty (trimmed), reset `config[key]` to `DEFAULT_CONFIG[key]`. Otherwise use the existing parse path.

- [ ] **Step 1: Apply the fix to `configField` in ExportPanel.tsx**

Find the `onChange` handler inside `configField`. It looks like:

```tsx
onChange={(e) => {
  const val = isInt ? parseInt(e.target.value, 10) : parseFloat(e.target.value)
  if (!isNaN(val)) setConfig((prev) => ({ ...prev, [key]: val }))
}}
```

Replace it with:

```tsx
onChange={(e) => {
  if (e.target.value.trim() === '') {
    setConfig((prev) => ({ ...prev, [key]: DEFAULT_CONFIG[key] }))
    return
  }
  const val = isInt ? parseInt(e.target.value, 10) : parseFloat(e.target.value)
  if (!isNaN(val)) setConfig((prev) => ({ ...prev, [key]: val }))
}}
```

- [ ] **Step 2: Run typecheck**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm typecheck
```

Expected: exit 0, no errors.

- [ ] **Step 3: Commit**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin
git add frontend/src/components/ExportPanel.tsx
git commit -m "fix(F): numeric input empty-state resets to default (no stale value)"
```

---

### Task 3: Backend bool-as-int guard (Item 3 — E review minor)

**Files:**
- Modify: `backend/app.py:130-154` — `_validate_export_config` function
- Modify: `backend/tests/test_app.py:439` — add new test class at the end

**Interfaces:**
- Consumes: existing `_validate_export_config(config: dict)` returning `(ok: bool, error_response)`
- Produces: same function, now rejecting booleans before isinstance(int/float) check; new test `TestExportBoolParamRejection`

**Context:** In Python, `isinstance(True, int)` is `True` (bool is a subclass of int). So `{"limit": true}` currently passes validation and is forwarded to the job as `1`. The fix adds a `isinstance(v, bool)` pre-check that returns 400 for any numeric param that receives a boolean.

- [ ] **Step 1: Add the bool guard to `_validate_export_config` in app.py**

Current code (lines 150–153):

```python
    for key, cond, msg in checks:
        if key in config:
            if not cond(config[key]):
                return False, _json({"error": f"Invalid config: {msg}"}, 400)
    return True, None
```

Replace with:

```python
    for key, cond, msg in checks:
        if key in config:
            v = config[key]
            if isinstance(v, bool):
                return False, _json({"error": f"Invalid config: {key} must not be a boolean"}, 400)
            if not cond(v):
                return False, _json({"error": f"Invalid config: {msg}"}, 400)
    return True, None
```

- [ ] **Step 2: Add the new test class to test_app.py**

Append at the end of `/Users/admin/Personal/MPC_Digital_Twin/backend/tests/test_app.py` (before `if __name__ == "__main__": unittest.main()` — replace that block with the class + the `if __name__` block):

```python
class TestExportBoolParamRejection(unittest.TestCase):
    """Item 3 (E review): boolean values for numeric export params must be
    rejected with 400 BEFORE the job starts (Python isinstance(True, int) is
    True so without this guard True would pass as 1).
    """

    def setUp(self):
        # Isolate from prior export_status state (avoid 409 conflicts).
        app_module.export_status.clear()

    def tearDown(self):
        app_module.export_status.clear()

    def _post_export(self, config):
        from litestar.testing import TestClient

        class _NoThread:
            daemon = True

            def start(self):
                pass

        with mock.patch.object(app_module.threading, "Thread",
                               side_effect=lambda *a, **kw: _NoThread()):
            with TestClient(app=app_module.app) as client:
                return client.post(
                    "/api/export",
                    json={"site_name": "TestSite", "config": config},
                )

    def test_bool_limit_returns_400(self):
        """{"config": {"limit": true}} must return 400 (not start a job)."""
        resp = self._post_export({"limit": True})
        self.assertEqual(resp.status_code, 400, resp.text)

    def test_bool_sample_interval_returns_400(self):
        resp = self._post_export({"sample_interval": True})
        self.assertEqual(resp.status_code, 400, resp.text)

    def test_bool_simplify_epsilon_returns_400(self):
        resp = self._post_export({"simplify_epsilon": True})
        self.assertEqual(resp.status_code, 400, resp.text)

    def test_bool_zone_min_stops_returns_400(self):
        resp = self._post_export({"zone_min_stops": False})
        self.assertEqual(resp.status_code, 400, resp.text)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run targeted tests to confirm the bool cases pass**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/test_app.py -k "material or export" -v
```

Expected: all existing export tests pass + the new `TestExportBoolParamRejection` tests pass.

- [ ] **Step 4: Run full backend test suite**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/ -q
```

Expected: 142 passed + 1 xfailed (138 original + 4 new bool tests), no failures.

- [ ] **Step 5: Run golden/determinism gate**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```

Expected: all pass, byte-identical (validation doesn't touch artifacts).

- [ ] **Step 6: Commit**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin
git add backend/app.py backend/tests/test_app.py
git commit -m "fix(F): reject boolean values for numeric export params (400)"
```

---

### Task 4: Vitest + RTL stack (Item 4 — C-f4)

**Files:**
- Modify: `frontend/package.json` — add devDependencies + `"test"` script
- Modify: `frontend/vite.config.ts` — add `test` block
- Create: `frontend/src/test/setup.ts` — vitest setup importing jest-dom
- Create: `frontend/src/components/__tests__/ExportPanel.test.tsx` — component tests

**Interfaces:**
- Consumes: `ExportPanel` (default export from `./ExportPanel`), `ExportToggle` (default export from `./ExportToggle`)
- Produces: `pnpm test` green, `pnpm typecheck` still clean

**Important notes for the test file:**
- Mock `global.fetch` for all `/api/sites` and `/api/materials` calls.
- Mock `global.EventSource` to prevent real SSE connections.
- The `DEFAULT_CONFIG` in ExportPanel is not exported — tests should not rely on its internal values.
- Chakra UI v3 wraps need a `<ChakraProvider>` — use a `renderWithChakra` helper.

- [ ] **Step 1: Install devDependencies**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm add -D vitest @testing-library/react @testing-library/jest-dom jsdom @testing-library/user-event
```

Expected: packages installed, pnpm-lock.yaml updated. No errors.

- [ ] **Step 2: Add `test` block to vite.config.ts**

In `/Users/admin/Personal/MPC_Digital_Twin/frontend/vite.config.ts`, add a `test` block inside `defineConfig`. Import `defineConfig` from `'vite'` already exists. Add a reference directive for Vitest types at the top:

Replace the entire file with:

```ts
/// <reference types="vitest" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { VitePWA } from 'vite-plugin-pwa'

// Dev server runs on :3000 and proxies API/SSE calls to the Litestar backend (:5001).
export default defineConfig({
  plugins: [
    react(),
    // Installable PWA: generates the web manifest + a Workbox service worker
    // (precaches the app shell) and auto-injects registration into index.html.
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['favicon.svg', 'apple-touch-icon.png'],
      manifest: {
        name: 'AMT Cycle Workbench',
        short_name: 'AMT Workbench',
        description: 'Turn AMT haul-truck telemetry into simulation files.',
        theme_color: '#FFCD11',
        background_color: '#f4f4f4',
        display: 'standalone',
        start_url: '/',
        scope: '/',
        icons: [
          { src: 'pwa-192x192.png', sizes: '192x192', type: 'image/png', purpose: 'any' },
          { src: 'pwa-512x512.png', sizes: '512x512', type: 'image/png', purpose: 'any' },
          { src: 'pwa-512x512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,svg,png,ico,woff2}'],
        // Don't let the SW intercept the API/SSE — those must hit the backend live.
        navigateFallbackDenylist: [/^\/api\//],
      },
    }),
  ],
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://localhost:5001',
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    globals: true,
  },
})
```

- [ ] **Step 3: Add `"test"` script to package.json**

In `/Users/admin/Personal/MPC_Digital_Twin/frontend/package.json`, inside `"scripts"`, add:

```json
"test": "vitest run"
```

The full scripts block should look like:

```json
"scripts": {
  "dev": "vite",
  "start": "vite",
  "typecheck": "tsc --noEmit",
  "build": "tsc --noEmit && vite build",
  "preview": "vite preview",
  "test": "vitest run"
},
```

- [ ] **Step 4: Create the Vitest setup file**

Create `/Users/admin/Personal/MPC_Digital_Twin/frontend/src/test/setup.ts`:

```ts
import '@testing-library/jest-dom'
```

- [ ] **Step 5: Add vitest types to tsconfig so `describe/it/expect` don't need imports**

The `vite.config.ts` already includes the `/// <reference types="vitest" />` directive (added in Step 2). The tsconfig `"include": ["src", "vite.config.ts"]` already includes vite.config.ts, so the triple-slash reference brings in `vitest/globals`. **No change to tsconfig.json needed.**

However, `@testing-library/jest-dom` adds matchers to the `expect` interface. Add its types to tsconfig:

In `/Users/admin/Personal/MPC_Digital_Twin/frontend/tsconfig.json`, change:

```json
"types": ["vite/client"]
```

to:

```json
"types": ["vite/client", "@testing-library/jest-dom"]
```

- [ ] **Step 6: Create the test file**

Create `/Users/admin/Personal/MPC_Digital_Twin/frontend/src/components/__tests__/ExportPanel.test.tsx`:

```tsx
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ChakraProvider, defaultSystem } from '@chakra-ui/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import ExportPanel from '../ExportPanel'
import ExportToggle from '../ExportToggle'

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function renderWithChakra(ui: React.ReactElement) {
  return render(<ChakraProvider value={defaultSystem}>{ui}</ChakraProvider>)
}

// A minimal EventSource stub that never fires events (prevents real SSE).
class MockEventSource {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSED = 2
  readyState = MockEventSource.CONNECTING
  onmessage: ((e: MessageEvent) => void) | null = null
  onerror: (() => void) | null = null
  close() { this.readyState = MockEventSource.CLOSED }
}

// ---------------------------------------------------------------------------
// Setup: reset fetch + EventSource mocks before each test
// ---------------------------------------------------------------------------

beforeEach(() => {
  vi.restoreAllMocks()
  // Prevent any real SSE connection.
  vi.stubGlobal('EventSource', MockEventSource)
})

// ---------------------------------------------------------------------------
// ExportToggle tests
// ---------------------------------------------------------------------------

describe('ExportToggle', () => {
  it('calls onToggle when clicked and not disabled', async () => {
    const user = userEvent.setup()
    const onToggle = vi.fn()
    // Need a minimal SVG icon function
    const icon = () => <svg />
    renderWithChakra(
      <ExportToggle icon={icon} label="Model" desc="desc" checked={false} disabled={false} onToggle={onToggle} />
    )
    await user.click(screen.getByRole('switch', { name: /Model/i }))
    expect(onToggle).toHaveBeenCalledOnce()
  })

  it('does not call onToggle when disabled', async () => {
    const user = userEvent.setup()
    const onToggle = vi.fn()
    const icon = () => <svg />
    renderWithChakra(
      <ExportToggle icon={icon} label="Model" desc="desc" checked={false} disabled={true} onToggle={onToggle} />
    )
    await user.click(screen.getByRole('switch', { name: /Model/i }))
    expect(onToggle).not.toHaveBeenCalled()
  })
})

// ---------------------------------------------------------------------------
// ExportPanel tests
// ---------------------------------------------------------------------------

describe('ExportPanel', () => {
  it('shows site dropdown populated from /api/sites', async () => {
    vi.spyOn(global, 'fetch').mockImplementation((url) => {
      const u = url as string
      if (u.includes('/api/sites')) {
        return Promise.resolve(new Response(JSON.stringify({
          sites: [
            { site_name: 'TestSite', site_short: 'TS', site_id: 1 },
            { site_name: 'OtherSite', site_short: 'OS', site_id: 2 },
          ],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (u.includes('/api/materials')) {
        return Promise.resolve(new Response(JSON.stringify({
          materials: [{ name: 'copper_ore', display_name: 'Copper Ore' }],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      return Promise.reject(new Error(`Unexpected fetch: ${u}`))
    })

    renderWithChakra(<ExportPanel />)

    // Sites dropdown should appear after fetch resolves
    await waitFor(() => {
      expect(screen.getByRole('combobox', { name: /select site/i })).toBeInTheDocument()
    })
    expect(screen.getByText('TestSite (TS)')).toBeInTheDocument()
    expect(screen.getByText('OtherSite (OS)')).toBeInTheDocument()
  })

  it('shows material dropdown populated from /api/materials', async () => {
    vi.spyOn(global, 'fetch').mockImplementation((url) => {
      const u = url as string
      if (u.includes('/api/sites')) {
        return Promise.resolve(new Response(JSON.stringify({
          sites: [{ site_name: 'S1', site_short: 'S', site_id: 1 }],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (u.includes('/api/materials')) {
        return Promise.resolve(new Response(JSON.stringify({
          materials: [
            { name: 'copper_ore', display_name: 'Copper Ore' },
            { name: 'iron_ore', display_name: 'Iron Ore' },
          ],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      return Promise.reject(new Error(`Unexpected fetch: ${u}`))
    })

    renderWithChakra(<ExportPanel />)

    await waitFor(() => {
      expect(screen.getByRole('combobox', { name: /select material/i })).toBeInTheDocument()
    })
    expect(screen.getByText('Copper Ore')).toBeInTheDocument()
    expect(screen.getByText('Iron Ore')).toBeInTheDocument()
  })

  it('disables Start Export when materials fetch fails', async () => {
    vi.spyOn(global, 'fetch').mockImplementation((url) => {
      const u = url as string
      if (u.includes('/api/sites')) {
        return Promise.resolve(new Response(JSON.stringify({
          sites: [{ site_name: 'S1', site_short: 'S', site_id: 1 }],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      if (u.includes('/api/materials')) {
        return Promise.resolve(new Response('{}', { status: 500 }))
      }
      return Promise.reject(new Error(`Unexpected fetch: ${u}`))
    })

    renderWithChakra(<ExportPanel />)

    await waitFor(() => {
      // Materials error state renders the retry button
      expect(screen.getByText(/Failed to load materials/i)).toBeInTheDocument()
    })

    const startBtn = screen.getByRole('button', { name: /Start Export/i })
    // The button should be present but disabled (opacity=0.5, cursor=not-allowed)
    expect(startBtn).toBeDisabled()
  })

  it('renders error state when sites fetch fails', async () => {
    vi.spyOn(global, 'fetch').mockImplementation((url) => {
      const u = url as string
      if (u.includes('/api/sites')) {
        return Promise.resolve(new Response('{}', { status: 503 }))
      }
      if (u.includes('/api/materials')) {
        return Promise.resolve(new Response(JSON.stringify({
          materials: [{ name: 'copper_ore', display_name: 'Copper Ore' }],
        }), { status: 200, headers: { 'Content-Type': 'application/json' } }))
      }
      return Promise.reject(new Error(`Unexpected fetch: ${u}`))
    })

    renderWithChakra(<ExportPanel />)

    await waitFor(() => {
      expect(screen.getByText(/Failed to load sites/i)).toBeInTheDocument()
    })
    // Retry button present
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })
})
```

**Notes on Chakra v3 import:** Chakra UI v3 changed the provider API. The import `{ ChakraProvider, defaultSystem }` from `@chakra-ui/react` is correct for v3. The `defaultSystem` is the default design system object. Check the Chakra v3 docs if the import path changes — the key is that `<ChakraProvider value={defaultSystem}>` is v3's provider pattern.

- [ ] **Step 7: Run typecheck to catch type errors in the test file**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm typecheck
```

If vitest globals (describe/it/expect/vi) aren't recognized: the `/// <reference types="vitest" />` directive in vite.config.ts + `"include": ["src", "vite.config.ts"]` in tsconfig should resolve them. If not, add `"vitest/globals"` to `tsconfig.json`'s `"types"` array.

If `@testing-library/jest-dom` matchers aren't recognized on `expect`: ensure `"@testing-library/jest-dom"` is in `tsconfig.json`'s `"types"` array (done in Step 5).

Expected: exit 0.

- [ ] **Step 8: Run the tests**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm test
```

Expected: all tests pass (6 tests: 2 ExportToggle + 4 ExportPanel).

If Chakra v3 provider import fails, try alternative:
```tsx
import { ChakraProvider, createSystem, defaultConfig } from '@chakra-ui/react'
const system = createSystem(defaultConfig)
// then use <ChakraProvider value={system}>
```

- [ ] **Step 9: Final combined check**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin/frontend && pnpm typecheck && pnpm test
cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/ -q
cd /Users/admin/Personal/MPC_Digital_Twin/backend && uv run pytest tests/test_golden.py tests/test_determinism.py -q
```

Expected:
- Frontend: typecheck clean, all tests green
- Backend: 142 passed + 1 xfailed
- Golden: byte-identical

- [ ] **Step 10: Commit**

```bash
cd /Users/admin/Personal/MPC_Digital_Twin
git add frontend/package.json \
        frontend/pnpm-lock.yaml \
        frontend/vite.config.ts \
        frontend/tsconfig.json \
        frontend/src/test/setup.ts \
        frontend/src/components/__tests__/ExportPanel.test.tsx
git commit -m "test(F): add Vitest + RTL stack with ExportPanel/ExportToggle tests"
```

---

### Task 5: Write the task report

**Files:**
- Create: `/Users/admin/Personal/MPC_Digital_Twin/.superpowers/sdd/task-f-report.md`

- [ ] **Step 1: Create report directory and file**

```bash
mkdir -p /Users/admin/Personal/MPC_Digital_Twin/.superpowers/sdd
```

Then write `/Users/admin/Personal/MPC_Digital_Twin/.superpowers/sdd/task-f-report.md` with:
- Status: DONE
- 4 commit hashes (from `git log --oneline -4`)
- Test summary: frontend (N tests, pnpm test output), backend (N passed + 1 xfailed), golden (pass)
- Any dep/config notes (e.g. Chakra v3 provider pattern used)
- Golden confirmation: byte-identical

---

## Self-Review

**Spec coverage check:**

| Requirement | Task |
|---|---|
| C-f3: extract ExportToggle | Task 1 |
| ExportToggle interface: icon, label, desc, checked, disabled, onToggle | Task 1 Step 1 |
| Import in both ImportButton + ExportPanel | Task 1 Steps 2–3 |
| pnpm typecheck clean after C-f3 | Task 1 Step 4 |
| Commit `refactor(F): extract shared ExportToggle component (no-op)` | Task 1 Step 5 |
| C-f1: empty input resets to DEFAULT_CONFIG | Task 2 |
| Keep valid-number path unchanged | Task 2 Step 1 |
| pnpm typecheck clean after C-f1 | Task 2 Step 2 |
| Commit `fix(F): numeric input empty-state resets to default (no stale value)` | Task 2 Step 3 |
| E review: bool guard in _validate_export_config | Task 3 Step 1 |
| 400 before isinstance check | Task 3 Step 1 |
| Test `{"config": {"limit": true}}` → 400 | Task 3 Step 2 |
| setUp with export_status.clear() | Task 3 Step 2 |
| Full backend suite green (138+4+1xfail) | Task 3 Steps 4–5 |
| Golden byte-identical | Task 3 Step 5 |
| Commit `fix(F): reject boolean values for numeric export params (400)` | Task 3 Step 6 |
| C-f4: add Vitest + RTL | Task 4 |
| pnpm add -D vitest @testing-library/react @testing-library/jest-dom jsdom @testing-library/user-event | Task 4 Step 1 |
| jsdom environment | Task 4 Step 2 |
| `"test": "vitest run"` in package.json | Task 4 Step 3 |
| Setup file importing jest-dom | Task 4 Step 4 |
| Sites dropdown test | Task 4 Step 6 |
| Materials dropdown test | Task 4 Step 6 |
| Start disabled when materials fail | Task 4 Step 6 |
| Error state renders | Task 4 Step 6 |
| ExportToggle toggles | Task 4 Step 6 |
| Mock global.fetch and global.EventSource | Task 4 Step 6 |
| pnpm test green | Task 4 Step 8 |
| pnpm typecheck still clean | Task 4 Step 7 |
| Commit `test(F): add Vitest + RTL stack with ExportPanel/ExportToggle tests` | Task 4 Step 10 |
| Report to .superpowers/sdd/task-f-report.md | Task 5 |

**Placeholder scan:** None found. All code blocks contain full implementations.

**Type consistency check:**
- `ExportToggle` props (icon, label, desc, checked, disabled, onToggle) are identical across definition in ExportToggle.tsx and all call sites in ImportButton.tsx, ExportPanel.tsx, and the test file.
- `IconFn` type is `(p?: { size?: number }) => ReactElement` — structurally identical in both ImportButton and ExportPanel local definitions, so passing them to the shared ExportToggle props is valid.
- `DEFAULT_CONFIG[key]` where `key: keyof ExportConfig` — `ExportConfig` values are all `number`, so the assignment `{ ...prev, [key]: DEFAULT_CONFIG[key] }` is type-safe.
