# RELAY Frontend

React, TypeScript (strict), Vite, Tailwind CSS, React Router, and TanStack Query frontend shell for **RELAY** (_the full-stack AI firm_).

## Frontend

### Run in Mock Mode (No Backend Required)

Copy the environment template and start Vite with `VITE_USE_MOCKS=true`:

```bash
cd frontend
npm install
cp .env.example .env   # sets VITE_USE_MOCKS=true and VITE_API_BASE_URL=http://localhost:8000
npm run dev
```

Or pass `VITE_USE_MOCKS=true` directly without creating `.env` (for example in PowerShell: `$env:VITE_USE_MOCKS="true"; npm run dev`).

Mock mode uses the in-app mock adapter (`src/mocks/mockAdapter.ts`) and scripted SSE event stream (`src/mocks/mockSse.ts`), plus enables the sidebar **Dev Role Switcher** (`client` vs `reviewer`) so role-filtered navigation and Human Review actions work end-to-end offline.

### Switch to the Real Backend

1. Start the FastAPI backend (`uvicorn backend.main:app`) and polling worker.
2. In `frontend/.env`, set:
   ```dotenv
   VITE_USE_MOCKS=false
   VITE_API_BASE_URL=http://localhost:8000
   ```
3. Restart `npm run dev`. No UI or feature code changes are required—`src/lib/api/` switches from `src/mocks/` to real HTTP requests (`fetch` / `XMLHttpRequest`) and authenticated `fetch` SSE (`Last-Event-ID` replay) automatically.

> **Security:** Only public `VITE_*` variables (`VITE_API_BASE_URL`, `VITE_USE_MOCKS`, and later the public Supabase publishable/anon key) may exist in `frontend/`. Never put secret, service-role, or Gemini keys in `frontend/`. Frontend code never calls Gemini or third-party AI providers directly.

### Add a Feature Folder (Auto-Registered)

Per `AGENTS.md` Section 5, create `frontend/src/features/<domain>/routes.tsx` exporting `featureRoutes` and `featureNav`:

```tsx
import type { FeatureNavEntry, FeatureRouteDefinition } from "../../app/featureRegistry";

export const featureNav: FeatureNavEntry = {
  id: "my_domain",
  label: "My Domain",
  path: "/my-domain",
  group: "services",
  order: 11,
  allowedRoles: ["client", "reviewer", "admin"],
};

export const featureRoutes: readonly FeatureRouteDefinition[] = [
  { path: "/my-domain", element: <MyDomainPage /> },
];
```

`src/app/featureRegistry.ts` automatically discovers all `../features/*/routes.tsx` modules via `import.meta.glob`—no edits to `src/app/router.tsx` or `src/App.tsx` are required.

### OpenAPI Type Generation (`npm run gen:api`)

Hand-written contract types live in `src/types/api.ts` (matching `docs/DATA_CONTRACTS.md` and `docs/API_INTEGRATION_CONTRACTS.md`). Once the backend exports `docs/contracts/openapi.json` via `scripts/export_openapi.py`:

```bash
npm run gen:api
```

`scripts/gen-api.mjs` runs `openapi-typescript ../docs/contracts/openapi.json -o src/types/api.generated.ts`. Generated schema types replace the hand-written definitions in `src/types/api.ts` once `docs/contracts/openapi.json` lands.

### Available Scripts

- `npm run dev` — Start Vite development server
- `npm run lint` — Run ESLint across `frontend/`
- `npm run format` / `npm run format:check` — Run Prettier formatting / check
- `npm run typecheck` — Strict TypeScript check (`tsc -b --noEmit`)
- `npm run test` — Run Vitest + React Testing Library suite
- `npm run build` — Production build (`tsc -b && vite build`)
- `npm run gen:api` — Generate OpenAPI TypeScript types when `../docs/contracts/openapi.json` exists
