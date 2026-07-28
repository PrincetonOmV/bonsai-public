# Bonsai

AI-powered Bluesky feed builder. Next.js frontend (`client/`) and Flask API (`server/`).

## Documentation

| Guide | When to use it |
| --- | --- |
| **[Local development](docs/LOCAL_DEVELOPMENT.md)** | Run server + client on your machine |
| **[Production deployment](docs/DEPLOYMENT_TWO_VMS.md)** | Two VMs — API + client, nginx, SSL, troubleshooting |
| [`server/README.md`](server/README.md) | Backend modules and architecture |
| [`client/README.md`](client/README.md) | Frontend routes and components |
| [`email-digest/README.md`](email-digest/README.md) | Email digest pipeline |

## Project layout

| Path | Role |
| --- | --- |
| `server/` | Flask app, Python deps, `.env` |
| `server/server/` | Application code (config, routes, agents, database) |
| `client/` | Next.js app |
| `client/components/` | React components (onboarding, feed management) |
| `email-digest/` | Digest rendering and Resend delivery (imported by server) |

## Quick start (local)

See **[docs/LOCAL_DEVELOPMENT.md](docs/LOCAL_DEVELOPMENT.md)** for the full walkthrough. Summary:

```bash
cp server/.env.example server/.env    # fill OPENAI_API_KEY, SESSION_SECRET, FERNET_KEY
cp client/.env.example client/.env.local

cd server && python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt
cd client && npm install
```

Two terminals:

```bash
# Terminal 1
cd server && source venv/bin/activate && DISABLE_STREAMS=true flask run

# Terminal 2
cd client && npm run dev
```

Open [http://localhost:3000](http://localhost:3000).
