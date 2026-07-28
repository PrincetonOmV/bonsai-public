# Production Deployment (Two VMs)

Run Bonsai in production with the **Flask API on one VM** and the **Next.js client on another**. Each VM gets its own domain, nginx reverse proxy, and Let's Encrypt certificate.

For local development on one machine, see [LOCAL_DEVELOPMENT.md](./LOCAL_DEVELOPMENT.md).

---

## Architecture

```
                    ┌─────────────────────────────┐
                    │  VM 1 — Server              │
  Bluesky clients ─►│  feed.yourdomain.com        │
                    │  nginx :443 → Flask :8090   │
                    └──────────────┬──────────────┘
                                   │ HTTPS (API)
                    ┌──────────────▼──────────────┐
  Users' browsers ─►│  VM 2 — Client              │
                    │  app.yourdomain.com         │
                    │  nginx :443 → Next.js :3000 │
                    └─────────────────────────────┘
```

**HTTPS is mandatory** on the server VM — Bluesky feed generators do not work over plain HTTP.

| VM | Example domain | Process | Public ports |
| --- | --- | --- | --- |
| **Server** | `feed.yourdomain.com` | Flask on `127.0.0.1:8090` | 80, 443 (nginx only) |
| **Client** | `app.yourdomain.com` | Next.js on `127.0.0.1:3000` | 80, 443 (nginx only) |

Do **not** expose ports 8090 or 3000 to the internet. Only nginx listens on 80/443.

---

## Prerequisites

Before starting:

- [ ] Two Ubuntu 22.04 VMs (2 GB RAM minimum each), each with a public IP
- [ ] DNS A record: `feed.yourdomain.com` → server VM IP
- [ ] DNS A record: `app.yourdomain.com` → client VM IP
- [ ] Bluesky account + app password (for `publish_feed.py`)
- [ ] OpenAI API key (or Azure OpenAI credentials)
- [ ] SSH key access to both VMs

Using a real domain (not a raw IP) is strongly recommended — Let's Encrypt provides free SSL and Bluesky requires HTTPS.

---

## Cross-VM configuration

These settings must agree across both VMs:

| Setting | Where | Value |
| --- | --- | --- |
| `HOSTNAME` | Server `.env` | `feed.yourdomain.com` — ATProto service identity |
| `ALLOWED_ORIGIN` | Server `.env` | `https://app.yourdomain.com` — CORS + post-OAuth redirect |
| `NEXT_PUBLIC_API_URL` | Client `.env.local` | `https://feed.yourdomain.com` — browser calls server directly |

Also set on the **server** `.env`:

```bash
COOKIE_SECURE=true
SITE_URL=https://app.yourdomain.com
OAUTH_CLIENT_ID=https://feed.yourdomain.com/api/oauth/client-metadata.json
OAUTH_REDIRECT_URI=https://feed.yourdomain.com/api/oauth/callback
```

OAuth client metadata and the callback endpoint live on the **server** domain. After login, users are redirected to the **client** domain (`ALLOWED_ORIGIN/feeds`).

---

## VM 1 — Server

SSH into the server VM.

### 1. System packages

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-pip python3-venv nginx certbot python3-certbot-nginx
```

### 2. DNS and SSL

```bash
nslookup feed.yourdomain.com   # should return server VM IP
sudo certbot --nginx -d feed.yourdomain.com
sudo certbot renew --dry-run
```

If certbot configures nginx automatically, verify and reload:

```bash
sudo nginx -t
sudo systemctl reload nginx
```

### 3. Clone and install

```bash
cd ~
git clone <repository-url> bonsai
cd bonsai/server
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### 4. Configure environment

```bash
cp .env.example .env
nano .env
```

Required values (full list in `.env.example`):

```bash
HOSTNAME='feed.yourdomain.com'
ALLOWED_ORIGIN='https://app.yourdomain.com'
SITE_URL='https://app.yourdomain.com'
COOKIE_SECURE=true

HANDLE='your-handle.bsky.social'
PASSWORD='your-app-password'
RECORD_NAME='your-feed-id'
DISPLAY_NAME='Your Feed Name'

OPENAI_API_KEY='sk-...'
SESSION_SECRET='...'    # python -c "import secrets; print(secrets.token_hex(32))"
FERNET_KEY='...'        # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

OAUTH_CLIENT_ID='https://feed.yourdomain.com/api/oauth/client-metadata.json'
OAUTH_REDIRECT_URI='https://feed.yourdomain.com/api/oauth/callback'

# Email digests (optional)
# RESEND_API_KEY=re_...
# FROM_EMAIL=digest@yourdomain.com
# ENABLE_EMAIL_DIGEST_SCHEDULER=true
```

Create `server/.flaskenv`:

```bash
FLASK_APP=server.app
FLASK_RUN_PORT=8090
FLASK_RUN_HOST=127.0.0.1
HOSTNAME=feed.yourdomain.com
ENABLE_SCHEDULED_FEEDS=true
```

Keep `FLASK_RUN_HOST=127.0.0.1` when using nginx.

### 5. Publish feed to Bluesky

Run **before** starting the server in production:

```bash
source venv/bin/activate
python publish_feed.py
```

Add the printed `FEED_URI` to `.env` and `.flaskenv`.

### 6. Nginx (server)

If certbot did not create a full config, add this manually:

```bash
sudo nano /etc/nginx/sites-available/bonsai-server
```

```nginx
server {
    listen 80;
    server_name feed.yourdomain.com;
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl;
    server_name feed.yourdomain.com;

    ssl_certificate /etc/letsencrypt/live/feed.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/feed.yourdomain.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    location /api/ {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 600s;
        proxy_connect_timeout 600s;
        proxy_send_timeout 600s;
        proxy_buffering off;
        proxy_http_version 1.1;
    }

    location /xrpc/ {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location /.well-known/ {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location = / {
        proxy_pass http://127.0.0.1:8090;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/bonsai-server /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

### 7. Service user (recommended)

```bash
sudo adduser --system --group bonsai
sudo mkdir -p /home/bonsai
sudo rsync -a ~/bonsai/ /home/bonsai/bonsai/
sudo chown -R bonsai:bonsai /home/bonsai/bonsai
```

Use your admin user instead of `bonsai` if you prefer — update paths below accordingly.

### 8. Systemd service

```bash
sudo nano /etc/systemd/system/bonsai-server.service
```

```ini
[Unit]
Description=Bonsai Server
After=network.target

[Service]
Type=simple
User=bonsai
WorkingDirectory=/home/bonsai/bonsai/server
Environment="PATH=/home/bonsai/bonsai/server/venv/bin"
Environment="DISABLE_STREAMS=true"
ExecStart=/home/bonsai/bonsai/server/venv/bin/python -m flask run --host=127.0.0.1 --port=8090
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable bonsai-server
sudo systemctl start bonsai-server
sudo systemctl status bonsai-server
```

### 9. Verify server

```bash
curl https://feed.yourdomain.com/api/health
curl https://feed.yourdomain.com/.well-known/did.json
sudo journalctl -u bonsai-server -f
```

---

## VM 2 — Client

SSH into the client VM.

### 1. System packages

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y nginx certbot python3-certbot-nginx
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

### 2. DNS and SSL

```bash
nslookup app.yourdomain.com
sudo certbot --nginx -d app.yourdomain.com
```

### 3. Clone and install

```bash
cd ~
git clone <repository-url> bonsai
cd bonsai/client
npm install
```

### 4. Configure environment

```bash
nano .env.local
```

```bash
NEXT_PUBLIC_API_URL=https://feed.yourdomain.com
```

Do **not** set `API_URL` in production — that variable is for local dev rewrites only. No trailing slash.

### 5. Build

```bash
npm run build
```

### 6. Systemd service

```bash
sudo nano /etc/systemd/system/bonsai-client.service
```

```ini
[Unit]
Description=Bonsai Client
After=network.target

[Service]
Type=simple
User=bonsai
WorkingDirectory=/home/bonsai/bonsai/client
ExecStart=/usr/bin/npm start -- -H 127.0.0.1 -p 3000
Restart=always
RestartSec=10
Environment="PORT=3000"

[Install]
WantedBy=multi-user.target
```

Ensure the repo is owned by `bonsai` on this VM too (same rsync/chown steps as the server VM).

```bash
sudo systemctl daemon-reload
sudo systemctl enable bonsai-client
sudo systemctl start bonsai-client
sudo systemctl status bonsai-client
```

### 7. Nginx (client)

```bash
sudo nano /etc/nginx/sites-available/bonsai-client
```

```nginx
server {
    listen 80;
    server_name app.yourdomain.com;
    return 301 https://$server_name$request_uri;
}

server {
    listen 443 ssl;
    server_name app.yourdomain.com;

    ssl_certificate /etc/letsencrypt/live/app.yourdomain.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/app.yourdomain.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection 'upgrade';
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_cache_bypass $http_upgrade;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/bonsai-client /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

### 8. Verify client

1. Open `https://app.yourdomain.com`
2. DevTools → Network — API calls should go to `https://feed.yourdomain.com/api/...`
3. Log in; confirm no CORS errors

---

## Post-deployment checklist

### Server VM
- [ ] `https://feed.yourdomain.com/api/health` returns success
- [ ] `https://feed.yourdomain.com/.well-known/did.json` resolves
- [ ] Feed appears in the Bluesky app
- [ ] `bonsai-server` enabled and running
- [ ] Ports 8090 and 3000 **not** open in cloud NSG / firewall

### Client VM
- [ ] UI loads at `https://app.yourdomain.com`
- [ ] Login (OAuth or app password) succeeds
- [ ] Feed generation completes
- [ ] `bonsai-client` enabled and running

### Both
- [ ] SSL valid (`sudo certbot certificates`)
- [ ] Services survive reboot
- [ ] Backups configured (see below)

### Quick health check

```bash
# DNS
nslookup feed.yourdomain.com
nslookup app.yourdomain.com

# HTTPS
curl https://feed.yourdomain.com/api/health
curl https://app.yourdomain.com

# Services
sudo systemctl status bonsai-server    # on server VM
sudo systemctl status bonsai-client    # on client VM
sudo systemctl status nginx            # on both VMs
```

---

## Optional: discovery search data

Feed/list/starter-pack type-ahead in the UI comes from the `DiscoveredContent` table on the **server VM**.

| Script | Populates | Source |
| --- | --- | --- |
| `scrape_blueskydirectory.py` | Feeds and lists | blueskydirectory.com (network) |
| `scrape_starterpacks_local.py` | Starter packs | Local HTML files |

Account search uses Bluesky's API directly — no scraper needed.

**Order:** run `scrape_blueskydirectory.py` first, then `scrape_starterpacks_local.py`.

```bash
cd ~/bonsai/server
source venv/bin/activate
python scrape_blueskydirectory.py
```

For starter packs, create `example-to-scrape/starter-packs/` at the repo root and save HTML pages as `page_01.html`, `page_02.html`, etc., then:

```bash
python scrape_starterpacks_local.py
```

No server restart required.

---

## Azure deployment

Create **one VM per role** (server + client) in the Azure Portal:

- **Image:** Ubuntu 22.04 LTS
- **Size:** Standard_B2s minimum (2 vCPU, 4 GB RAM)
- **Auth:** SSH public key

**NSG inbound rules (per VM):**

| Port | Purpose |
| --- | --- |
| 22 | SSH — restrict to your IP or Bastion, not `0.0.0.0/0` |
| 80 | HTTP (redirect to HTTPS) |
| 443 | HTTPS |

Do **not** open 8090 or 3000 publicly when using nginx.

Point DNS A records at each VM's public IP, then follow the server and client sections above. Enable Azure Backup for `feed_database.db` on the server VM.

---

## Security

**Goals:** only 80/443 public; SSH locked down; apps run as an unprivileged user.

**SSH hardening:**

```bash
sudo nano /etc/ssh/sshd_config
# PasswordAuthentication no
# PermitRootLogin no
sudo systemctl restart ssh
```

**Host firewall (`ufw`):**

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow from <your-ip> to any port 22 proto tcp
sudo ufw enable
```

**Secrets:** never commit `.env` or `.env.local`. Rotate API keys periodically. Set `COOKIE_SECURE=true` on HTTPS.

**OAuth:** keep `server/oauth_client_secret.jwk.json` stable across deploys so existing sessions remain valid.

---

## Monitoring, logging, and backups

**Logs:**

```bash
sudo journalctl -u bonsai-server -f   # server VM
sudo journalctl -u bonsai-client -f   # client VM
sudo tail -f /var/log/nginx/error.log   # both VMs
tail -f ~/bonsai/server/logs/app.log    # if present
```

**Database backup (server VM):**

```bash
mkdir -p ~/backups
cp ~/bonsai/server/feed_database.db ~/backups/feed_database_$(date +%Y%m%d).db

# Daily cron (crontab -e):
# 0 2 * * * cp ~/bonsai/server/feed_database.db ~/backups/feed_database_$(date +\%Y\%m\%d).db
```

**Config backup:**

```bash
cp ~/bonsai/server/.env ~/backups/server_env_$(date +%Y%m%d).txt
cp ~/bonsai/client/.env.local ~/backups/client_env_$(date +%Y%m%d).txt
```

**SSL renewal:** certbot auto-renews; verify with `sudo certbot renew --dry-run`.

---

## Troubleshooting

### Configuration errors

**`HOSTNAME` or `FEED_URI` not set**

Set in `server/.env` and `.flaskenv`. Run `python publish_feed.py` if `FEED_URI` is missing.

**CORS errors in browser**

Set server `ALLOWED_ORIGIN=https://app.yourdomain.com` (the **client** domain, not the server domain).

**OAuth redirect fails**

- `OAUTH_REDIRECT_URI` → server domain (`https://feed.…/api/oauth/callback`)
- `ALLOWED_ORIGIN` → client domain (post-login redirect target)
- `OAUTH_CLIENT_ID` → server domain metadata URL

**Client cannot reach API**

Verify `NEXT_PUBLIC_API_URL=https://feed.yourdomain.com`, server is up, and NSG allows 443 on the server VM.

**Session cookie not sent**

`COOKIE_SECURE=true` on HTTPS. Both domains must use HTTPS in production.

### SSL / DNS

```bash
sudo certbot certificates
sudo certbot renew
nslookup feed.yourdomain.com
openssl s_client -connect feed.yourdomain.com:443 -servername feed.yourdomain.com
```

If certbot fails during setup, ensure port 80 is open and DNS has propagated (check https://dnschecker.org).

### Systemd

**`status=217/USER`** — user in the unit file does not exist. Fix `User=` to match `whoami` or the `bonsai` service account.

**`status=203/EXEC`** — bad path. Verify venv and npm exist:

```bash
ls -la /home/bonsai/bonsai/server/venv/bin/python
which npm
```

**Service exits immediately:**

```bash
sudo journalctl -u bonsai-server -n 50 --no-pager
sudo journalctl -u bonsai-client -n 50 --no-pager
```

Common causes: missing env vars, port conflict (`sudo lsof -i :8090`), database permissions.

### Database (server VM)

**Database locked** — stop duplicate processes:

```bash
sudo systemctl stop bonsai-server
ps aux | grep flask
sudo systemctl start bonsai-server
```

**Corruption** — restore from `~/backups/` or delete `feed_database.db` to recreate (loses data).

### OpenAI

```bash
curl https://api.openai.com/v1/models -H "Authorization: Bearer $OPENAI_API_KEY"
sudo journalctl -u bonsai-server -n 50
```

Check quota, key validity, and Azure vs standard OpenAI config in `.env`.

---

## Reference

### Key environment variables

| Variable | VM | Required | Description |
| --- | --- | --- | --- |
| `HOSTNAME` | Server | Yes | Server domain (`feed.…`) |
| `FEED_URI` | Server | Yes | From `publish_feed.py` |
| `ALLOWED_ORIGIN` | Server | Yes | Client domain (`https://app.…`) |
| `SESSION_SECRET` | Server | Yes | Session signing key |
| `FERNET_KEY` | Server | Yes | Encrypts stored passwords |
| `OPENAI_API_KEY` | Server | Yes* | Or Azure OpenAI vars |
| `OAUTH_CLIENT_ID` | Server | Yes | Server metadata URL |
| `OAUTH_REDIRECT_URI` | Server | Yes | Server callback URL |
| `COOKIE_SECURE` | Server | Prod | `true` on HTTPS |
| `NEXT_PUBLIC_API_URL` | Client | Yes | Server domain (`https://feed.…`) |

\* At least one AI provider group required. See [`server/.env.example`](../server/.env.example).

### Useful commands

```bash
# Services
sudo systemctl restart bonsai-server
sudo systemctl restart bonsai-client
sudo journalctl -u bonsai-server -f

# Nginx
sudo nginx -t
sudo systemctl reload nginx

# SSL
sudo certbot certificates
sudo certbot renew --dry-run
```

### Ports

| Port | Bind | Exposed publicly? |
| --- | --- | --- |
| 8090 | Server localhost | No — nginx proxies |
| 3000 | Client localhost | No — nginx proxies |
| 80, 443 | nginx | Yes |

### File locations

| Path | Purpose |
| --- | --- |
| `server/.env` | Server secrets |
| `server/.flaskenv` | Flask CLI + scheduler flags |
| `server/feed_database.db` | SQLite database |
| `server/oauth_client_secret.jwk.json` | OAuth ES256 key (auto-generated) |
| `client/.env.local` | Client production config |
