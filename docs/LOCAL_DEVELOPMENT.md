# Local Development

Run Bonsai on your machine for development — Flask API and Next.js UI as two local processes. No domain, nginx, or SSL required.

For production on two VMs, see [DEPLOYMENT_TWO_VMS.md](./DEPLOYMENT_TWO_VMS.md).

---

## Prerequisites

- **Python 3.12+** (or a recent 3.x)
- **Node.js 18+** and npm
- **Bluesky account** (app password or OAuth-capable PDS)
- **OpenAI API key** (or Azure OpenAI credentials)

---

## Architecture

Everything runs on one machine:

The client does not talk to Bluesky directly. All API and ATProto logic lives in `server/`.

Component docs: [`server/README.md`](../server/README.md), [`client/README.md`](../client/README.md), [`email-digest/README.md`](../email-digest/README.md).

---

## 1. Configure environment

### Server

```bash
cp server/.env.example server/.env
```

Edit `server/.env`. At minimum set:

| Variable | How to get it |
| --- | --- |
| `OPENAI_API_KEY` | Your OpenAI key (or configure Azure vars instead) |
| `SESSION_SECRET` | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `FERNET_KEY` | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `HOSTNAME` | `127.0.0.1` for local dev |
| `ALLOWED_ORIGIN` | `http://localhost:3000` (must match where the client runs) |

Create `server/.flaskenv` (gitignored — not in the repo):

```bash
FLASK_APP=server.app
FLASK_RUN_PORT=8090
FLASK_RUN_HOST=127.0.0.1
HOSTNAME=127.0.0.1
```

`FEED_URI` is added after [publishing the feed](#4-publish-feed-to-bluesky-first-time) (step 4 below).

Every variable is documented in [`server/.env.example`](../server/.env.example).

### Client

```bash
cp client/.env.example client/.env.local
```

Ensure `API_URL` matches the Flask port (default **8090**):

```bash
API_URL=http://127.0.0.1:8090
```

Leave `NEXT_PUBLIC_API_URL` unset locally — the Next.js rewrite sends `/api/*` to Flask on the same origin, so session cookies work without CORS.

---

## 2. Install backend

```bash
cd server
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Or use the helper script:

```bash
cd server
./setupvenv.sh
source venv/bin/activate
```

---

## 3. Install frontend

```bash
cd client
npm install
```

---

## 4. Publish feed to Bluesky (first time)
Perform this step if you want to see a generated feed on Bluesky.
Register the generator record on Bluesky:

1. Set `HANDLE`, `PASSWORD`, `RECORD_NAME`, and `DISPLAY_NAME` in `server/.env` (see **Feed publishing** in `.env.example`).
2. Run:

```bash
cd server
source venv/bin/activate
python publish_feed.py
```

3. Copy the printed `FEED_URI` into `server/.env` and `server/.flaskenv`.

---

## 5. Run

Use two terminals.

**Terminal 1 — API** (recommended: no background firehose stream):

```bash
cd server
source venv/bin/activate
DISABLE_STREAMS=true flask run
```

Or:

```bash
cd server
./run_api_only.sh
```

Default URL: [http://127.0.0.1:8090](http://127.0.0.1:8090)

**Terminal 2 — Web app:**

```bash
cd client
npm run dev
```

Open [http://localhost:3000](http://localhost:3000).

---

## Authentication

Bonsai supports two login methods:

| Method | Notes |
| --- | --- |
| **OAuth** (recommended) | User authorizes on their PDS; no password stored in Bonsai |
| **App password** | Fallback for PDS instances without OAuth |

Set `AUTH_MODE` in `server/.env` to `oauth`, `app_password`, or `both` (default).

On first start the server auto-generates `server/oauth_client_secret.jwk.json` for OAuth client authentication. Keep this file stable across restarts so existing sessions stay valid.

OAuth uses the `atproto transition:generic` scope so Bonsai can publish feed generator records on the user's behalf.

---

## Useful scripts

| Script | Purpose |
| --- | --- |
| `server/run_api_only.sh` | `DISABLE_STREAMS=true flask run --debug` |
| `server/publish_feed.py` | Register feed on Bluesky; prints `FEED_URI` |
| `server/scrape_blueskydirectory.py` | Optional — populate feed/list search suggestions |
| `server/scrape_starterpacks_local.py` | Optional — add starter packs from local HTML files |

---

## Troubleshooting

**Server exits on import — missing `HOSTNAME` or `FEED_URI`**

Set both in `.env` or `.flaskenv`. Run `publish_feed.py` if you do not have a `FEED_URI` yet.

**Client API calls fail / connection refused**

Check that Flask is running on port 8090 and `API_URL` in `client/.env.local` matches.

**OAuth redirect errors**

`ALLOWED_ORIGIN` must be exactly `http://localhost:3000`. OAuth callback and client metadata URLs are derived from this value.

**Sessions reset on every restart**

Set `SESSION_SECRET` in `server/.env`.

**CORS errors in the browser**

Usually means `NEXT_PUBLIC_API_URL` is set locally when it should not be. For local dev, leave it unset and rely on the Next.js proxy.

For production deployment, see [DEPLOYMENT_TWO_VMS.md](./DEPLOYMENT_TWO_VMS.md).
