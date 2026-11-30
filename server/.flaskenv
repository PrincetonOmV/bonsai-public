FLASK_APP=server.app
FLASK_RUN_PORT=8090
FLASK_RUN_HOST=127.0.0.1

# Required by server/config.py for local dev
HOSTNAME=127.0.0.1
FEED_URI=at://did:plc:afrq44bvbpqcoy62xp3vy2et/app.bsky.feed.generator/bonsailocal

# Scheduler Configuration
# Set to 'true' to enable automatic feed generation
ENABLE_SCHEDULED_FEEDS=true
# How often to check for due schedules (in seconds)
SCHEDULER_CHECK_INTERVAL=120
# Maximum number of concurrent feed generations
SCHEDULER_MAX_CONCURRENT_JOBS=3

# Secrets (OPENAI_API_KEY, SESSION_SECRET, FERNET_KEY, etc.) belong in .env
