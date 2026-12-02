# Legal Document Review — Frontend v2 (Vue 3 + PrimeVue / Sakai style)

An alternative frontend for the AI-Powered Legal Document Review & Compliance
Checker, built with **Vue 3 + Vite + PrimeVue** using the **Sakai** visual style
(Aura theme, left side-panel navigation). It is functionally equivalent to the
React/Next.js frontend in `../frontend` and talks to the same FastAPI backend.

## Stack

- Vue 3 (`<script setup>` + TypeScript)
- Vite 6
- PrimeVue 4 + `@primeuix/themes` (Aura preset) + PrimeIcons
- Vue Router 4 (left side-panel navigation)

## Layout

- **Left side-panel** (`src/layout/AppSidebar.vue`) — grouped navigation
  (Overview, Contracts, Knowledge, System), driven by `src/layout/menu.ts`.
- **Topbar** (`src/layout/AppTopbar.vue`) — dev auth-token bar (stored in
  localStorage, sent as `Authorization: Bearer <token>`) + dark-mode toggle.
- **Footer** — deployment mode + API base URL + Swagger link.

## Getting started

```bash
npm install
cp .env.example .env.local   # set VITE_API_BASE_URL if the backend isn't on :8000
npm run dev                  # http://localhost:3100
```

Set the dev token in the topbar (default `dev-compliance-token`) so API calls
are authenticated.

## Scripts

| Script              | Purpose                          |
| ------------------- | -------------------------------- |
| `npm run dev`       | Start the Vite dev server (3100) |
| `npm run build`     | Production build to `dist/`      |
| `npm run preview`   | Preview the production build     |
| `npm run typecheck` | `vue-tsc --noEmit`               |

## Environment

| Variable                | Default                 | Meaning                         |
| ----------------------- | ----------------------- | ------------------------------- |
| `VITE_API_BASE_URL`     | `http://localhost:8000` | FastAPI backend base URL        |
| `VITE_DEPLOYMENT_MODE`  | `on_cloud`              | Surfaced in the footer          |

## Pages (mirrors frontend v1)

- **Home** `/` — intro + open an existing document by id
- **Dashboard** `/dashboard` — KPI metrics + CSV/PDF export
- **Upload** `/upload` — upload a `.docx` / `.pdf` Contract_Document
- **Compare** `/compare` — diff two contracts side-by-side
- **Repository** `/knowledge` — hybrid search + reusable clause library
- **Precedents** `/precedents` — store + search precedents
- **Ingestion** `/ingestion` — regulation/article upload + status change
- **Approved** `/approved-documents` — store approved-pattern documents
- **Configuration** `/config` — Document_Category taxonomy + Legal_Knowledge_API
- **Contract detail** `/contracts/:id` — status, run analysis, export, links
- **Review** `/contracts/:id/review` — side-by-side per-Clause review with
  inline validation / feedback / redline decisions + persistent advisory banner
- **Approval** `/contracts/:id/approval` — approval summary + approver decision

## UI language convention

Matching v1: component **labels** (menu, buttons, titles, table headers) are in
**English**; descriptions, messages, tooltips, and placeholders remain in
**Indonesian**. Backend domain/enum values (e.g. `Aktif`/`Diubah`/`Dicabut`,
approval decisions) are sent verbatim; only their on-screen labels are English.

## Notes

- The API client (`src/lib/api.ts`), auth (`src/lib/auth.ts`), and config
  (`src/lib/config.ts`) are ported from v1, adapted to Vite's `import.meta.env`.
- The advisory banner (Kebutuhan 23.1/23.2) has no dismiss control by design.
