# Print Far Home — web

Vite 8 + React 19 + TypeScript + Tailwind v3 + TanStack Query. UI tiếng Việt.

- `npm install`
- `npm run dev` — dev server (proxy `/api`, `/agent` -> `http://127.0.0.1:8000`, override with `PFH_HUB`)
- `npm run mock` — fake hub with both channels: admin on :8000 (password `demo`), print on :8001 (share password `share1234`, `SHARE_PASSWORD=-` = sharing off). Dev proxy targets :8000; use `PFH_HUB=http://127.0.0.1:8001 npm run dev -- --port 5175 --bypass-lock` (Vite 8 locks one dev server per project; `--bypass-lock` lets the second one start) to view the print channel
- `npm run build` — type-check + build to `dist/` (served by the hub at `/`)
