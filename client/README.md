# Bonsai Client

The web UI for Bonsai — a Next.js app where users log in with Bluesky, describe what they want in their feed, configure sources and preferences, and trigger feed generation. The generated feed is served on Bluesky via the Flask backend in `../server/`.

This folder is **UI only**. All Bluesky/ATProto integration live in the server. The client fetches data and sends commands over HTTP.

## Overview

| Area | Role |
| --- | --- |
| **`app/`** | Pages and routes (App Router) |
| **`components/`** | Reusable React UI — dialogs, header, login, shadcn primitives |
| **`lib/`** | API client, analytics, shared utilities |
| **`public/`** | Static assets (landing images, icons) |

Config at the root (`next.config.mjs`, `tailwind.config.ts`, `tsconfig.json`, `package.json`) wires up Next.js, Tailwind, and the dev proxy to Flask.

## User Flow

Most users follow this path after visiting the site:

```
/  landing + Bluesky login
 └─► /feeds  see all feeds, create new ones, pick which is active
 └─► /manage-feed?feed=<id>  edit one feed and run generation
```

A separate route serves **email digest** links:

```
/digest/<token>  read-only web view of a digest that was emailed to the user
```

### Routes

| Route | File | What it does |
| --- | --- | --- |
| `/` | `app/page.tsx` | Marketing page; OAuth or app-password login |
| `/feeds` | `app/feeds/page.tsx` | **Dashboard** — list feeds, create/copy/analyze, activate, rename, delete, schedule, email digest |
| `/manage-feed` | `app/manage-feed/page.tsx` | **Editor** — sources, preferences, exclusions, ranking, save, generate/re-generate |
| `/digest/[token]` | `app/digest/[token]/page.tsx` | Renders a stored digest snapshot (token comes from the email) |

Research opt-in/out is a dialog on `/feeds` (`ResearchConsentDialog`), not a separate section of the app.

## Connection to Server

The client does **not** define Next.js API routes. Instead, `next.config.mjs` rewrites browser requests to Flask:

```
Browser
  ├─ /, /feeds, /manage-feed, /digest/*     →  React pages (this repo)
  └─ /api/*, /xrpc/*                        →  proxied to Flask (../server)
```

`lib/api.ts` is the single entry point for backend calls — auth, feed CRUD, preferences, generation jobs, digest settings, research consent. Requests use `credentials: 'include'` so cookie-based sessions work.

Feed generation is **polled** (`/api/feed/job-status/<jobId>` from `manage-feed/page.tsx`), not streamed via SSE.

## Folder structure

```
client/
├── app/
│   ├── layout.tsx              Root layout, fonts, metadata
│   ├── globals.css             Tailwind + CSS variables
│   ├── page.tsx                Landing (/)
│   ├── landing.module.css      Landing-only styles
│   ├── feeds/                  Feed dashboard
│   ├── manage-feed/            Feed editor (largest page in the codebase)
│   └── digest/[token]/         Dynamic route for digest web view
│
├── components/
│   ├── app-header.tsx          Logged-in header; wraps /feeds and /manage-feed
│   ├── digest-settings-dialog.tsx
│   ├── research-consent-dialog.tsx
│   ├── onboarding/
│   │   └── login-page.tsx      Bluesky login UI (used by landing page)
│   └── ui/                     shadcn/ui primitives in active use
│
├── lib/
│   ├── api.ts                  HTTP client for all server endpoints
│   ├── analytics.ts            Optional Google Analytics helpers
│   └── utils.ts                e.g. cn() for class names
│
└── public/
    └── landing/                Marketing images and favicon
```

### `app/`

Next.js [App Router](https://nextjs.org/docs/app) — folders map to URLs, `page.tsx` is the route component. Bracket folders like `[token]` are dynamic segments.

Pages are client components (`"use client"`) because they rely on React state, effects, and browser APIs (localStorage, `fetch`).

### `components/`

Shared UI that is not tied to a single route. When adding new features, prefer new files here over growing `feeds/page.tsx` or `manage-feed/page.tsx` further.

- **`ui/`** — Low-level design-system pieces (shadcn/Radix). Only components the app actually uses are kept; add new ones via shadcn CLI when needed.
- **`onboarding/`** — Login flow extracted from the landing page.

### `lib/`

Non-UI code shared across pages. `api.ts` is the main integration surface with the server and is a likely future split point (e.g. `lib/api/auth.ts`, `lib/api/feeds.ts`).

## Configuration

Environment variables are documented in [`.env.example`](.env.example). For local dev:

```bash
cp .env.example .env.local
```

Only `NEXT_PUBLIC_*` variables are visible in the browser. `API_URL` is read by Next.js at build/dev time to proxy `/api/*` to Flask.
