# Bonsai Server

Flask backend for Bonsai, which authenticates users with Bluesky, stores feed configs, runs AI-powered feed generation, serves personalized feeds on ATProto, and orchestrates scheduled refresh and email digests. The Next.js app in `../client/` talks to this API over HTTP; digest rendering and sending logic lives in `../email-digest/`.

This folder is **backend only**. No React UI — browser pages are served by the client, which proxies `/api/*` and `/xrpc/*` here.

## Overview

| Area | Role |
| --- | --- |
| **`server/app.py`** | Flask app — auth, feed CRUD, digest routes, ATProto endpoints, scheduler/stream startup |
| **`server/feed_api.py`** | Feed generation jobs, schedule CRUD, background pipeline |
| **`server/database.py`** | Peewee models and SQLite schema (`feed_database.db`) |
| **`server/config.py`** | Loads `.env`, validates `HOSTNAME` / `FEED_URI`, AI/OAuth/digest settings |
| **`server/*_agent.py`** | AI pipeline — planner, explorer, curator, eliciter |
| **`server/scheduler.py`** | Feed regen scheduler + email digest scheduler |
| **`server/email_digest_service.py`** | Post collection, ranking orchestration, Resend sends |
| **`server/algos/`** | ATProto `getFeedSkeleton` handlers (per-user vs firehose) |
| **`server/platform_adapters/`** | Platform-specific helpers (Bluesky wraps `email-digest/`) |
| **`server/*_stream.py`** | Optional background post ingestion (firehose, user timeline, planned) |

Utility scripts at the repo root of this folder: `publish_feed.py` (register feed generator), `setupvenv.sh`, `run_api_only.sh`.

## Request Flow

Most client actions hit REST endpoints under `/api/*`. Bluesky clients read the generated feed via ATProto:

```
Client (Next.js)
 └─► POST /api/auth/login or /api/oauth/*        session cookie
 └─► /api/user/feeds/*                           create/edit feeds, digest settings
 └─► POST /api/feed/generate                     start background job
 └─► GET  /api/feed/job-status/<jobId>           poll until complete

Bluesky app
 └─► GET /xrpc/app.bsky.feed.getFeedSkeleton     Bearer JWT → posts from UserFeed JSON
```

### Feed generation pipeline

`feed_api.generate_feed_background()` runs asynchronously after `POST /api/feed/generate`:

```
planner_agent.create_feed_plan()     sources + preferences → action plan
 └─► explorer_agent.execute_plan()    fetch posts from Bluesky (search, feeds, lists, …)
 └─► data_filter / curator_agent      LLM + embedding filter, Weighted Borda ranking
 └─► UserFeed.posts_json              saved post list (merged on incremental runs)
 └─► email_digest_service             collect posts into digest window; optional "feed is live" email
```

Manual generation from the client is a **full refresh**. Schedulers use **incremental** mode with throttling.

### Auth

| Mode | How it works |
| --- | --- |
| **OAuth** (recommended) | `POST /api/oauth/authorize` → Bluesky redirect → callback sets HttpOnly session cookie |
| **App password** | Client sends Bluesky JWT (+ optional password) → `POST /api/auth/register` or `/login` |
| **Feed reads** | `Authorization: Bearer <user JWT>` on `getFeedSkeleton` (separate from web session) |

`AUTH_MODE` in `.env` controls which login methods are allowed (`oauth`, `app_password`, or `both`).

### Route groups

| Group | Examples | Purpose |
| --- | --- | --- |
| **ATProto service** | `/`, `/.well-known/did.json`, `/xrpc/app.bsky.feed.*` | Feed generator identity and skeleton |
| **Auth** | `/api/auth/*`, `/api/oauth/*` | Register, login, logout, session |
| **Feeds** | `/api/user/feeds`, `/<id>`, `/toggle` | Multi-feed CRUD, activate, rename, delete |
| **Generation** | `/api/feed/generate`, `/job-status/<id>` | Async feed build (from `feed_api.py`) |
| **Digest** | `/api/user/feeds/<id>/digest/*`, `/api/email-feedback/*` | Subscribe, send-now, feedback, unsubscribe |
| **Onboarding AI** | `/api/elicit_preferences`, `/api/generate-feed-from-description` | Preference and source inference |
| **Search** | `/api/search/*`, `/api/metadata/*` | Discovery catalog + Bluesky URL resolution |
| **Ops** | `/api/scheduler/*`, `/api/diagnostic/*` | Scheduler status/trigger, admin diagnostics |

Digest web JSON is served at `/digest/<token>`; the client renders the human-readable page at `/digest/[token]`.

## Connection to Client

```
Browser
  ├─ /, /feeds, /manage-feed, /digest/*     →  React (../client)
  └─ /api/*, /xrpc/*                        →  Flask (this folder, default :8090)
```

`../client/lib/api.ts` is the HTTP client — auth, feed CRUD, generation polling, digest settings, research consent. Requests use `credentials: 'include'` for cookie sessions.

Generation progress is **polled** via `/api/feed/job-status/<jobId>`, not streamed.

## Connection to email-digest

The server adds `../email-digest/` to `sys.path` at runtime. Digest **settings and storage** live here; **rendering and Resend** live in `email-digest/`.

```
FeedScheduler / manual generate
 └─► email_digest_service.collect_posts_for_digest()   → EmailDigestPosts table

DigestScheduler (ENABLE_EMAIL_DIGEST_SCHEDULER=true)
 └─► send_scheduled_digest_for_feed()
       → feed_ranker, mjml_processor, resend_sender   (email-digest/)
       → EmailDigestSession + EmailFeedbackToken      (server DB)
```

See [`../email-digest/README.md`](../email-digest/README.md) for the digest pipeline in detail.

## Folder structure

```
server/
├── server/
│   ├── app.py                  Flask routes, stream + scheduler startup
│   ├── feed_api.py             Generation jobs, schedules, background pipeline
│   ├── config.py               Env loading and derived settings
│   ├── database.py             Peewee models (User, UserFeeds, UserFeed, digest tables, …)
│   ├── user_auth.py            Web session JWT, register/login
│   ├── auth.py                 Bearer JWT for ATProto feed requests
│   ├── atproto_oauth.py        OAuth 2.0 + DPoP for Bluesky login
│   ├── bsky_client.py          Unified Bluesky client (OAuth refresh, app password)
│   ├── encryption.py           Fernet encryption for stored passwords
│   ├── planner_agent.py        Build fetch plan from sources/preferences
│   ├── explorer_agent.py       Execute plan against Bluesky API
│   ├── curator_agent.py        LLM/embedding filter + Borda ranking
│   ├── eliciter_agent.py       Infer preferences from follows/likes
│   ├── data_filter.py          Firehose callback; recency helpers for generation
│   ├── data_stream.py          Firehose subscriber (default stream mode)
│   ├── user_stream.py          Poll authenticated user timeline
│   ├── planned_stream.py       AI-planned content refresh on interval
│   ├── scheduler.py            FeedScheduler + DigestScheduler
│   ├── email_digest_service.py Per-feed digest collection and send orchestration
│   ├── scheduled_logger.py     Per-job log files for scheduled runs
│   ├── logger.py               Console + logs/ file logging
│   ├── algos/
│   │   ├── feed.py             Default firehose algorithm (Post table)
│   │   └── user_feed.py        Per-user algorithm (UserFeed JSON)
│   └── platform_adapters/
│       └── bluesky_adapter.py  Wraps email-digest BlueskyFetcher
│
├── requirements.txt            Python dependencies
├── .env.example                Secrets and deployment env template
├── setupvenv.sh                Create venv and pip install
├── run_api_only.sh             flask run with DISABLE_STREAMS=true
├── publish_feed.py             Register app.bsky.feed.generator → FEED_URI
└── feed_database.db            SQLite DB (created at runtime, gitignored)
```

### `server/server/`

Core application package. `app.py` creates the Flask app, registers `feed_api` routes, starts schedulers on import, and optionally launches a background stream thread.

### Agents

- **Planner** — turns feed sources and preference text into a structured fetch plan.
- **Explorer** — runs the plan (search, timelines, aggregate feeds, lists, starter packs).
- **Curator** — filters and ranks candidates with embeddings + LLM; writes `_relevance_priority` used later by email ranking.
- **Eliciter** — onboarding-only; suggests preferences from account activity.

### `algos/`

Maps `FEED_URI` to a handler for `getFeedSkeleton`. User-facing Bonsai feeds use `user_feed.py` (posts keyed by requester DID). The legacy firehose algo reads from the `Post` table populated by `data_stream.py`.

### Background services

| Service | Env | Role |
| --- | --- | --- |
| **FeedScheduler** | `ENABLE_SCHEDULED_FEEDS=true` | Auto incremental regen for active/inactive feeds |
| **DigestScheduler** | `ENABLE_EMAIL_DIGEST_SCHEDULER=true` | Send due email digests |
| **data_stream** | `STREAM_MODE=firehose` (default) | Index network firehose into `Post` |
| **user_stream** | `STREAM_MODE=user_feed` | Poll one user's timeline |
| **planned_stream** | `STREAM_MODE=planned` | AI-planned refresh from a content profile |

Set `DISABLE_STREAMS=true` to run API + schedulers without stream threads (`run_api_only.sh` does this).

## Configuration

| File | Contents |
| --- | --- |
| **`.env`** (from `.env.example`, gitignored) | Secrets and deployment: `OPENAI_*`, `SESSION_SECRET`, `FERNET_KEY`, `HOSTNAME`, `FEED_URI`, `ALLOWED_ORIGIN`, OAuth, Resend, stream credentials |
| **`.flaskenv`** (gitignored, create locally) | Flask CLI: `FLASK_APP=server.app`, `FLASK_RUN_PORT=8090`, scheduler flags (`ENABLE_SCHEDULED_FEEDS`, `SCHEDULER_CHECK_INTERVAL`, …) |
| **`config.py`** | Python module that reads env, picks AI provider (OpenAI vs Azure), derives `SERVICE_DID`, validates required vars |

`config.py` raises at import if `HOSTNAME` or `FEED_URI` is missing — set them in `.env` or `.flaskenv` before starting.

Environment variables are fully documented in [`.env.example`](.env.example). Email digest and Resend settings are under **Email digest** in that file.
