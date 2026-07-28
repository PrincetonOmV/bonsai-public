# Bonsai Email Digest

Python library for building and sending per-feed email digests (i.e., fetch Bluesky posts, rank them, render responsive HTML from MJML, and deliver via Resend). Users configure digest frequency and delivery time in the web app while the Flask backend in `../server/` orchestrates collection, scheduling, and sending.

This folder is **digest logic only**. User settings, post storage, scheduling, feedback endpoints, and the web digest view live in the server and client.

## Overview

| Module | Role |
| --- | --- |
| **`bluesky_fetcher.py`** | Authenticate with ATProto, batch-fetch engagement, normalize posts for email (media, quotes, replies, stats) |
| **`feed_ranker.py`** | Select top posts via Weighted Borda Count (relevance, engagement, recency) with source/topic diversity |
| **`mjml_processor.py`** | Render post cards and sections from `email.mjml` into HTML |
| **`resend_sender.py`** | Send via Resend; mint feedback tokens and digest sessions in the server DB |
| **`email.mjml`** | MJML email shell (header, summary slot, post list, footer links) |
| **`config.py`** | Loads env vars from `.env` (optional local overrides) |

Dependencies (`atproto`, `resend`, `mjml`) are declared in `../server/requirements.txt` — install the server venv, not a separate package here.

## Digest Flow

After a user subscribes on `/feeds`, the server runs this pipeline on a schedule:

```
Feed generation (server)
 └─► collect_posts_for_digest()     store posts in rolling window (EmailDigestPosts)
 └─► refresh_digest_engagement()    update likes/reposts/replies via platform adapter

DigestScheduler (server, when ENABLE_EMAIL_DIGEST_SCHEDULER=true)
 └─► send_scheduled_digest_for_feed()
       ├─ filter (English, non-replies, dedup vs recent sends)
       ├─ bluesky_fetcher.format_post_for_email()
       ├─ feed_ranker.rank_posts_for_email()
       ├─ mjml_processor.generate_email_html()
       └─ resend_sender.send_digest_email()  →  Resend API
             └─ feedback tokens + EmailDigestSession saved for web view
```

Users can also open a stored digest in the browser:

```
/digest/<token>  read-only web view (client) backed by EmailDigestSession (server)
```

Feedback links in each post card hit `/api/email-feedback/<token>` and can update feed preferences for future digests.

## Connection to Server

The server adds this directory to `sys.path` at runtime (`email_digest_service._load_email_digest_env()`). Nothing in this folder is imported as an installed package.

```
server/server/email_digest_service.py   collection, ranking orchestration, "feed is live" email
server/server/scheduler.py              DigestScheduler — picks due feeds and calls send
server/server/platform_adapters/        BlueskyAdapter wraps BlueskyFetcher for all platforms
server/server/app.py                    /api/email-feedback, /api/user/email-digest/unsubscribe
client/app/digest/[token]/              web digest view linked from emails
```

Typical call chain for a scheduled send:

```
DigestScheduler
  → send_scheduled_digest_for_feed()     (email_digest_service.py)
      → rank_posts_for_email()           (feed_ranker.py)
      → ResendSender.send_digest_email() (resend_sender.py)
          → MJMLProcessor.generate_email_html() (mjml_processor.py)
          → BlueskyFetcher (via BlueskyAdapter) for engagement refresh
```

## Folder structure

```
email-digest/
├── config.py              Env loading (Bluesky, Resend, recipients, subject)
├── bluesky_fetcher.py     BlueskyFetcher — auth, batch engagement, post formatting
├── feed_ranker.py         rank_posts_for_email() and helpers (Borda, diversity)
├── mjml_processor.py      MJMLProcessor — template fill, post cards, Gmail size trim
├── resend_sender.py       ResendSender — send_email(), send_digest_email()
└── email.mjml             MJML layout with {posts_html}, {feed_summary}, footer links
```

### `bluesky_fetcher.py`

`BlueskyFetcher` turns raw feed posts into email-ready dicts: author avatars, Bluesky URLs, image/video/GIF embeds, quote posts, reply context, and engagement stats. `fetch_posts_engagement_batch()` hydrates up to 25 URIs per API call with rate-limit backoff.

The server's `BlueskyAdapter` prefers per-user credentials when available and falls back to the public Bluesky API.

### `feed_ranker.py`

`rank_posts_for_email()` is the main entry point. It filters by time window and language, deduplicates by URI, then scores posts with Weighted Borda Count using:

- **`_relevance_priority`** from the curator agent (default weight 0.6)
- **Engagement** — likes + 3× reposts + 2× replies, optionally normalized by follower count (0.3)
- **Recency** (0.1)

Weights can be overridden per feed from user preferences. Additional passes ensure source diversity, topic coverage from preferences, and exclusion of low-quality or feedback-blocked content.

### `mjml_processor.py`

`MJMLProcessor` loads `email.mjml`, injects rendered post HTML (avatars, category badges, stats, feedback buttons), compiles MJML to HTML, and trims posts if the output exceeds Gmail's ~95 KB clip limit.

Links in the footer use `api_base_url` (from the server's `SITE_URL`) for manage-feed, unsubscribe, and per-post feedback actions.

### `resend_sender.py`

`ResendSender` wraps the Resend API with batching (max 50 recipients), retries on transient errors, and a 25 MB size guard.

`send_digest_email()` renders HTML, sends the message, and — when `user_did` is provided — creates `EmailFeedbackToken` rows and an `EmailDigestSession` in the server database so feedback links and `/digest/<token>` work.

**Note:** Disable click tracking for the sending domain in the Resend dashboard; otherwise feedback URLs get rewritten to tracking redirects.

## Configuration

Environment variables are documented in [`../server/.env.example`](../server/.env.example) under **Email digest**. For local dev, set Resend credentials in `server/.env`:

```bash
RESEND_API_KEY=re_your-resend-api-key
FROM_EMAIL=digest@getbonsai.org
FROM_NAME=Bonsai Feed Digest
SITE_URL=http://127.0.0.1:8090
ENABLE_EMAIL_DIGEST_SCHEDULER=true
```

Optional overrides can also live in `email-digest/.env` (loaded by the server without overriding existing env):

| Variable | Purpose |
| --- | --- |
| `BLUESKY_HANDLE` / `BLUESKY_PASSWORD` | Fallback Bluesky login for fetcher (server adapter usually uses per-user creds) |
| `RESEND_API_KEY` | Resend API key |
| `FROM_EMAIL` / `FROM_NAME` | Sender identity |
| `RECIPIENT_EMAILS` | Comma-separated list for standalone/testing sends |
| `EMAIL_SUBJECT` | Default subject when none is passed to `send_digest_email()` |

Scheduler tuning (`EMAIL_DIGEST_CHECK_INTERVAL`, `MAX_CONCURRENT_DIGESTS`, `EMAIL_DIGEST_JITTER_MINUTES`) lives in `server/.env` only.
