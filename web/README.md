# Print Far Home — web

Vite + React 18 + TypeScript + Tailwind v3 + TanStack Query. UI tiếng Việt.

- `npm install`
- `npm run dev` — dev server (proxy `/api`, `/agent` -> `http://127.0.0.1:8000`, override with `PFH_HUB`)
- `npm run mock` — fake hub on :8000 (password `demo`) for UI work without the real server
- `npm run build` — type-check + build to `dist/` (served by the hub at `/`)
