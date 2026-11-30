import sys
import os
import signal
import threading
import json
import atexit
import secrets as _secrets
import re
import math
from datetime import datetime, timezone, timedelta
from functools import wraps
from urllib.parse import urlencode

from flask import Flask, jsonify, request
from flask import redirect as flask_redirect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from server import config, data_stream, user_stream, planned_stream, feed_api
from server.logger import logger
from server.scheduler import start_scheduler, stop_scheduler, get_scheduler
from server.algos import algos
from server.data_filter import operations_callback
from server.eliciter_agent import get_preferences, suggest_topics, get_suggestions_from_likes
from server.user_auth import (
    register_user, validate_user_auth, UserAuthError,
    verify_bluesky_jwt, create_session_token, SESSION_TOKEN_EXPIRY_HOURS,
)
from server.encryption import encrypt_value
from server.explorer_agent import get_authenticated_account_info, get_bluesky_client
from server.database import (
    User, UserPreferences, UserFeeds, FeedSources, UserFeed,
    FeedSchedule, OAuthSession, EmailDigestSession, EmailFeedbackToken, db,
)

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scrape_blueskydirectory import DiscoveredContent

DISABLE_STREAMS = os.environ.get('DISABLE_STREAMS', '').lower() in ('1', 'true', 'yes', 't')

app = Flask(__name__)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["200 per minute"],
    storage_uri="memory://",
)


@app.errorhandler(Exception)
def handle_exception(e):
    """Central error handler -- prevents leaking internal details to clients."""
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return jsonify({'error': e.description}), e.code
    logger.error(f"Unhandled exception: {e}", exc_info=True)
    return jsonify({'error': 'Internal server error'}), 500


@app.errorhandler(404)
def not_found(e):
    return jsonify({'error': 'Not found'}), 404


@app.errorhandler(405)
def method_not_allowed(e):
    return jsonify({'error': 'Method not allowed'}), 405


# Register feed API endpoints
feed_api.register_feed_endpoints(app)

stream_stop_event = threading.Event()

# Start the scheduler
logger.info("Initializing feed scheduler...")
try:
    start_scheduler()
    logger.info("Feed scheduler initialization completed")
except Exception as e:
    logger.error(f"Failed to start scheduler: {str(e)}")

# Register cleanup function for app shutdown
def cleanup():
    logger.info("Shutting down application...")
    if not DISABLE_STREAMS:
        stream_stop_event.set()
    stop_scheduler()
    logger.info("Application shutdown complete")

atexit.register(cleanup)

# Start the stream only if not disabled
if not DISABLE_STREAMS:
    # Choose the appropriate stream module based on config
    if config.STREAM_MODE == 'planned':
        if not config.USER_HANDLE or not config.USER_PASSWORD:
            logger.error("USER_HANDLE and USER_PASSWORD must be set in .env for planned mode")
            sys.exit(1)
        if not config.AI_ENABLED:
            logger.error("AI credentials must be configured for planned mode")
            sys.exit(1)
        logger.info(f"Starting in planned mode with account {config.USER_HANDLE}")
        logger.info(f"Using content profile: {config.CONTENT_PROFILE_PATH}")
        stream_module = planned_stream
    elif config.STREAM_MODE == 'user_feed':
        if not config.USER_HANDLE or not config.USER_PASSWORD:
            logger.error("USER_HANDLE and USER_PASSWORD must be set in .env for user_feed mode")
            sys.exit(1)
        logger.info(f"Starting in user_feed mode with account {config.USER_HANDLE}")
        stream_module = user_stream
    else:
        logger.info("Starting in firehose mode (all Bluesky posts)")
        stream_module = data_stream

    # Start the selected stream
    stream_thread = threading.Thread(
        target=stream_module.run, args=(config.SERVICE_DID, operations_callback, stream_stop_event,)
    )
    stream_thread.start()
else:
    logger.info("Running with streams disabled (API endpoints only)")


def sigint_handler(*_):
    if not DISABLE_STREAMS:
        print('Stopping data stream...')
        stream_stop_event.set()
    sys.exit(0)


signal.signal(signal.SIGINT, sigint_handler)


@app.route('/')
def index():
    if DISABLE_STREAMS:
        return 'Bluesky Feed Generator (API-only mode, streams disabled)'
        
    if config.STREAM_MODE == 'planned':
        stream_type = "AI-planned feed"
    elif config.STREAM_MODE == 'user_feed':
        stream_type = "user feed"
    else:
        stream_type = "global firehose"
    return f'Bluesky Feed Generator (using {stream_type})'


@app.route('/.well-known/did.json', methods=['GET'])
def did_json():
    if not config.SERVICE_DID.endswith(config.HOSTNAME):
        return '', 404

    return jsonify({
        '@context': ['https://www.w3.org/ns/did/v1'],
        'id': config.SERVICE_DID,
        'service': [
            {
                'id': '#bsky_fg',
                'type': 'BskyFeedGenerator',
                'serviceEndpoint': f'https://{config.HOSTNAME}'
            }
        ]
    })


@app.route('/xrpc/app.bsky.feed.describeFeedGenerator', methods=['GET'])
def describe_feed_generator():
    feeds = [{'uri': uri} for uri in algos.keys()]
    response = {
        'encoding': 'application/json',
        'body': {
            'did': config.SERVICE_DID,
            'feeds': feeds
        }
    }
    return jsonify(response)


@app.route('/xrpc/app.bsky.feed.getFeedSkeleton', methods=['GET'])
def get_feed_skeleton():
    feed = request.args.get('feed', default=None, type=str)
    algo = algos.get(feed)
    if not algo:
        return 'Unsupported algorithm', 400

    # Validate authentication and get user DID
    from server.auth import AuthorizationError, validate_auth
    try:
        requester_did = validate_auth(request)
        logger.info(f"Feed request from {requester_did}")
    except AuthorizationError:
        return 'Unauthorized', 401

    try:
        cursor = request.args.get('cursor', default=None, type=str)
        limit = request.args.get('limit', default=20, type=int)
        
        # Check if this is a user-specific feed
        from server.algos import user_feed
        from server.algos import MYFEEDBUILDER_FEED_URI
        
        # List of all user-specific feed URIs
        user_feed_uris = [user_feed.uri, MYFEEDBUILDER_FEED_URI]
        
        if feed in user_feed_uris:
            # Pass user DID to algorithm for personalized feed
            logger.info(f"Using user-specific feed for {requester_did}")
            body = algo(requester_did, cursor, limit)
            logger.info(f"Feed response for user {requester_did}: {body}")
        else:
            # Use standard algorithm without user DID
            logger.info(f"Using standard feed algorithm for {feed}")
            body = algo(cursor, limit)
            logger.info(f"Standard feed response: {body}")
    except ValueError:
        return 'Malformed cursor', 400
    except Exception as e:
        logger.error(f"Error in get_feed_skeleton: {str(e)}")
        return f'Error processing feed request', 500

    return jsonify(body)

COOKIE_SECURE = os.environ.get('COOKIE_SECURE', '').lower() in ('1', 'true', 'yes')
COOKIE_SAMESITE = 'None' if COOKIE_SECURE else 'Lax'


def _set_session_cookie(response, token: str):
    """Set the HttpOnly session cookie on a Flask response."""
    response.set_cookie(
        'session',
        token,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite=COOKIE_SAMESITE,
        path='/',
        max_age=SESSION_TOKEN_EXPIRY_HOURS * 3600,
    )
    return response


def _clear_session_cookie(response):
    """Clear the session cookie."""
    response.delete_cookie('session', path='/', samesite=COOKIE_SAMESITE)
    return response


# Add CORS headers to enable cross-origin requests
@app.after_request
def add_cors_headers(response):
    allowed_origin = os.environ.get('ALLOWED_ORIGIN', 'http://localhost:3000')
    response.headers['Access-Control-Allow-Origin'] = allowed_origin
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type,Authorization'
    response.headers['Access-Control-Allow-Methods'] = 'GET,POST,PUT,DELETE,OPTIONS'
    response.headers['Access-Control-Allow-Credentials'] = 'true'
    return response


def require_auth(f):
    """Decorator that validates session auth and injects the user object."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if request.method == 'OPTIONS':
            return '', 204
        success, user, error_msg = validate_user_auth(request)
        if not success:
            return jsonify({'error': error_msg}), 401
        return f(user, *args, **kwargs)
    return wrapper


@app.route('/api/elicit_preferences', methods=['POST', 'OPTIONS'])
@limiter.limit("5 per minute")
@require_auth
def elicit_preferences(_user):
    data = request.json
    if not data or 'follows' not in data:
        return jsonify({'error': 'Invalid request, "follows" field is required'}), 400
    
    follows = data.get('follows', [])
    
    try:
        # Get preferences and metadata from the eliciter agent
        result = get_preferences(follows)
        
        # Return the preferences and metadata
        return jsonify({
            'preferences': result.get('preferences', []),
            'metadata': result.get('metadata', {})
        })
    except Exception as e:
        logger.error(f"Error in elicit_preferences endpoint: {e}")
        return jsonify({'error': 'Failed to process preferences'}), 500

# Add user authentication endpoints
@app.route('/api/auth/register', methods=['POST', 'OPTIONS'])
@limiter.limit("10 per minute")
def auth_register():
    if request.method == 'OPTIONS':
        return '', 204
    
    data = request.json
    if not data:
        return jsonify({'error': 'Invalid request'}), 400
    
    did = data.get('did')
    handle = data.get('handle')
    access_jwt = data.get('accessJwt')
    bluesky_handle = data.get('bluesky_handle')
    bluesky_password = data.get('password')
    
    if not did or not handle or not access_jwt:
        return jsonify({'error': 'Missing required fields (did, handle, accessJwt)'}), 400
    
    verified_did = verify_bluesky_jwt(access_jwt, did)
    
    if not verified_did:
        return jsonify({'error': 'Invalid JWT token'}), 401
        
    if verified_did != did:
        return jsonify({'error': 'Mismatched JWT token (issuer does not match provided DID)'}), 401
    
    try:
        if not bluesky_handle and handle:
            bluesky_handle = handle
            
        user = register_user(did, handle, bluesky_handle, bluesky_password)
        session_token = create_session_token(user.did, user.handle)
        
        logger.info(f"User registered successfully: {handle} ({did})")
        resp = jsonify({
            'success': True,
            'message': 'User registered successfully',
            'user': {
                'did': user.did,
                'handle': user.handle
            }
        })
        return _set_session_cookie(resp, session_token)
    except UserAuthError as e:
        logger.error(f"UserAuthError in register: {e}")
        return jsonify({'error': 'Registration failed'}), 500
    except Exception as e:
        logger.error(f"Unexpected error in register: {e}")
        return jsonify({'error': 'Server error during registration'}), 500

@app.route('/api/auth/login', methods=['POST', 'OPTIONS'])
@limiter.limit("10 per minute")
def auth_login():
    if request.method == 'OPTIONS':
        return '', 204
    
    data = request.json
    if not data:
        return jsonify({'error': 'Invalid request'}), 400
    
    did = data.get('did')
    access_jwt = data.get('accessJwt')
    bluesky_handle = data.get('bluesky_handle')
    bluesky_password = data.get('password')
    
    if not did or not access_jwt:
        return jsonify({'error': 'Missing required fields (did, accessJwt)'}), 400
    
    verified_did = verify_bluesky_jwt(access_jwt, did)
    
    if not verified_did:
        return jsonify({'error': 'Invalid JWT token'}), 401
        
    if verified_did != did:
        return jsonify({'error': 'Mismatched JWT token (issuer does not match provided DID)'}), 401
    
    try:
        user = User.get_or_none(User.did == did)
        
        if not user:
            return jsonify({'error': 'User not registered'}), 404
        
        if bluesky_handle and bluesky_handle != user.bluesky_handle:
            user.bluesky_handle = bluesky_handle
        
        if bluesky_password:
            user.bluesky_password = encrypt_value(bluesky_password)
            
        user.last_login = datetime.now(timezone.utc)
        user.save()
        
        session_token = create_session_token(user.did, user.handle)
        
        logger.info(f"User logged in successfully: {user.handle} ({did})")
        resp = jsonify({
            'success': True,
            'message': 'Login successful',
            'user': {
                'did': user.did,
                'handle': user.handle
            }
        })
        return _set_session_cookie(resp, session_token)
    except Exception as e:
        logger.error(f"Login error: {e}")
        return jsonify({'error': 'Server error during login'}), 500


@app.route('/api/user/research-consent', methods=['GET', 'OPTIONS'])
@require_auth
def get_research_consent(user):
    return jsonify({
        'success': True,
        'research_consent': user.research_consent,
        'research_consent_date': (
            user.research_consent_date.isoformat()
            if user.research_consent_date and hasattr(user.research_consent_date, 'isoformat')
            else None
        ),
    })


@app.route('/api/user/research-consent', methods=['POST'])
@require_auth
def update_research_consent(user):
    data = request.json
    if data is None or 'consent' not in data:
        return jsonify({'error': 'Missing "consent" field (true or false)'}), 400

    consent_value = bool(data['consent'])
    user.research_consent = consent_value
    user.research_consent_date = datetime.now(timezone.utc)
    user.save()

    logger.info(f"User {user.did} set research_consent={consent_value}")
    return jsonify({
        'success': True,
        'research_consent': user.research_consent,
        'message': 'Research consent updated',
    })


@app.route('/api/auth/me', methods=['GET', 'OPTIONS'])
@require_auth
def auth_me(user):
    """Return the current authenticated user's basic info."""
    return jsonify({'did': user.did, 'handle': user.handle})


@app.route('/api/auth/logout', methods=['POST', 'OPTIONS'])
def auth_logout():
    if request.method == 'OPTIONS':
        return '', 204

    # Revoke OAuth tokens if the user has an active session
    success, user, _ = validate_user_auth(request)
    if success and user:
        try:
            from server.bsky_client import _get_oauth_session_dict
            from server.atproto_oauth import revoke_oauth_tokens
            session_dict = _get_oauth_session_dict(user.did)
            if session_dict:
                client_secret_jwk = _get_oauth_client_secret_jwk()
                revoke_oauth_tokens(session_dict, config.OAUTH_CLIENT_ID, client_secret_jwk)
                OAuthSession.delete().where(OAuthSession.did == user.did).execute()
                logger.info(f"Revoked OAuth tokens and cleaned up session for {user.did}")
        except Exception as e:
            logger.warning(f"OAuth token revocation during logout failed: {e}")

    resp = jsonify({'success': True, 'message': 'Logged out'})
    return _clear_session_cookie(resp)


def _resolve_did_to_handle(did: str) -> str:
    """Resolve a DID to a human-readable handle via the PLC directory."""
    from server.atproto_security import safe_get
    try:
        plc_resp = safe_get(f"https://plc.directory/{did}")
        if plc_resp.status_code == 200:
            for aka in plc_resp.json().get('alsoKnownAs', []):
                if aka.startswith('at://'):
                    return aka.replace('at://', '')
    except Exception:
        pass
    return did


# ---------------------------------------------------------------------------
# OAuth endpoints
# ---------------------------------------------------------------------------

def _get_oauth_client_secret_jwk():
    """Load (or create) the persistent OAuth client secret key."""
    from authlib.jose import JsonWebKey
    from authlib.common.security import generate_token as gen_tok

    key_path = config.OAUTH_CLIENT_SECRET_JWK_PATH
    if os.path.exists(key_path):
        with open(key_path, 'r') as f:
            return JsonWebKey.import_key(json.loads(f.read()))

    key = JsonWebKey.generate_key('EC', 'P-256', is_private=True)
    key_dict = json.loads(key.as_json(is_private=True))
    key_dict['kid'] = gen_tok(16)
    key = JsonWebKey.import_key(key_dict)

    os.makedirs(os.path.dirname(key_path) or '.', exist_ok=True)
    with open(key_path, 'w') as f:
        f.write(json.dumps(key_dict))
    logger.info(f"Generated new OAuth client secret key at {key_path}")
    return key


@app.route('/api/oauth/client-metadata.json', methods=['GET'])
def oauth_client_metadata():
    """Serve the public OAuth client metadata document."""
    from server.atproto_oauth import build_client_metadata

    client_secret_jwk = _get_oauth_client_secret_jwk()
    meta = build_client_metadata(
        client_id=config.OAUTH_CLIENT_ID,
        redirect_uri=config.OAUTH_REDIRECT_URI,
        client_name='Bonsai Feed Builder',
        client_secret_jwk=client_secret_jwk,
        scope=config.OAUTH_SCOPE,
    )
    return jsonify(meta)


# Server-side storage for pending OAuth authorization requests (state -> request data).
# In production with multiple workers, replace with Redis or a DB table.
_oauth_pending_requests: dict = {}

@app.route('/api/oauth/authorize', methods=['POST', 'OPTIONS'])
@limiter.limit("10 per minute")
def oauth_authorize():
    """Start the OAuth authorization flow. Returns a redirect URL."""
    if request.method == 'OPTIONS':
        return '', 204

    if config.AUTH_MODE == 'app_password':
        return jsonify({'error': 'OAuth is disabled (AUTH_MODE=app_password)'}), 400

    data = request.json or {}
    handle = data.get('handle', '').strip()
    if not handle:
        return jsonify({'error': 'handle is required'}), 400

    handle = handle.lstrip('@')

    try:
        from server.atproto_oauth import start_authorization

        client_secret_jwk = _get_oauth_client_secret_jwk()
        auth_data = start_authorization(
            handle=handle,
            client_id=config.OAUTH_CLIENT_ID,
            redirect_uri=config.OAUTH_REDIRECT_URI,
            scope=config.OAUTH_SCOPE,
            client_secret_jwk=client_secret_jwk,
        )

        _oauth_pending_requests[auth_data['state']] = auth_data
        logger.info(f"OAuth authorization started for {handle} (state={auth_data['state'][:8]}...)")
        return jsonify({'redirect_url': auth_data['redirect_url']})
    except Exception as e:
        logger.error(f"OAuth authorize error: {e}", exc_info=True)
        return jsonify({'error': f'Failed to start OAuth flow: {e}'}), 500


def _get_redirect_origin() -> str:
    """Return the loopback redirect origin for OAuth callbacks."""
    allowed = os.environ.get('ALLOWED_ORIGIN', 'http://localhost:3000')
    return allowed.replace("://localhost", "://127.0.0.1")


# Where users land after Bluesky OAuth. Set FRONTEND_PATH=/app to use the bundled frontend.
FRONTEND_PATH = os.environ.get('FRONTEND_PATH', '/feeds')


@app.route('/api/oauth/callback', methods=['GET'])
def oauth_callback():
    """Handle the OAuth callback from the PDS after user authorization."""
    from server.atproto_oauth import exchange_code_for_tokens

    code = request.args.get('code')
    state = request.args.get('state')
    error = request.args.get('error')
    iss = request.args.get('iss')
    redirect_origin = _get_redirect_origin()

    if error:
        logger.warning(f"OAuth callback error: {error}")
        return flask_redirect(f"{redirect_origin}{FRONTEND_PATH}?error=oauth_denied")

    if not code or not state:
        return jsonify({'error': 'Missing code or state'}), 400

    auth_request = _oauth_pending_requests.pop(state, None)
    if not auth_request:
        return jsonify({'error': 'Invalid or expired state parameter'}), 400

    if iss and iss != auth_request.get('authserver_url'):
        logger.warning(f"Issuer mismatch: expected {auth_request.get('authserver_url')}, got {iss}")

    try:
        actual_client_id = auth_request.get('actual_client_id', config.OAUTH_CLIENT_ID)
        actual_redirect_uri = auth_request.get('actual_redirect_uri', config.OAUTH_REDIRECT_URI)
        client_secret_jwk = _get_oauth_client_secret_jwk()
        token_body, dpop_nonce = exchange_code_for_tokens(
            auth_request=auth_request,
            code=code,
            client_id=actual_client_id,
            redirect_uri=actual_redirect_uri,
            client_secret_jwk=client_secret_jwk,
        )

        did = token_body.get('sub')
        if not did:
            return jsonify({'error': 'Token response missing sub (DID)'}), 500

        if did != auth_request.get('did'):
            logger.warning(f"DID mismatch: auth request had {auth_request.get('did')}, token has {did}")

        expires_in = token_body.get('expires_in', 3600)
        token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

        # Per RFC 6749 §5.1, the token endpoint only returns ``scope`` when it
        # differs from what was requested. Treat a missing field as "the auth
        # server granted everything we asked for" and fall back to the
        # requested scope so we still record what the session can do.
        from server.atproto_oauth import scope_includes_write
        granted_scope = token_body.get('scope') or config.OAUTH_SCOPE
        if not scope_includes_write(granted_scope):
            logger.warning(
                f"OAuth session for {did} was granted scope '{granted_scope}', "
                "which does not include write access (transition:generic). "
                "Server-side writes on behalf of this user will fail."
            )

        with db.atomic():
            OAuthSession.replace(
                did=did,
                access_token=encrypt_value(token_body['access_token']),
                refresh_token=encrypt_value(token_body.get('refresh_token', '')),
                dpop_private_jwk=encrypt_value(auth_request['dpop_private_jwk']),
                dpop_authserver_nonce=dpop_nonce,
                dpop_pds_nonce='',
                authserver_url=auth_request['authserver_url'],
                pds_url=auth_request['pds_url'],
                token_expires_at=token_expires_at,
                granted_scope=granted_scope,
                updated_at=datetime.now(timezone.utc),
            ).execute()

        handle = _resolve_did_to_handle(did)

        is_new_user = User.get_or_none(User.did == did) is None
        user = register_user(did, handle)
        session_token = create_session_token(user.did, user.handle)

        logger.info(f"OAuth login successful for {handle} ({did})")

        has_feeds = UserFeeds.select().where(UserFeeds.user == did).count() > 0

        redirect_params = {'oauth': 'success'}
        if not has_feeds:
            redirect_params['newuser'] = 'true'
        if is_new_user:
            redirect_params['signup'] = 'true'

        redirect_url = f"{redirect_origin}{FRONTEND_PATH}?{urlencode(redirect_params)}"

        resp = flask_redirect(redirect_url)
        return _set_session_cookie(resp, session_token)
    except Exception as e:
        logger.error(f"OAuth callback error: {e}", exc_info=True)
        return flask_redirect(f"{redirect_origin}{FRONTEND_PATH}?error=oauth_failed")


# ---- Hosted frontend + hydrated feed posts ----
_FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static_frontend')


@app.route('/app', methods=['GET'])
def hosted_frontend():
    """Serve the bundled single-file frontend (same origin as the API, so cookies and OAuth just work)."""
    from flask import send_from_directory
    return send_from_directory(_FRONTEND_DIR, 'index.html')


@app.route('/api/user/feeds/<feed_id>/posts', methods=['GET', 'OPTIONS'])
@require_auth
def get_feed_posts(user, feed_id):
    """Return a generated feed's posts, already hydrated, for custom frontends.

    Same stored ranking that getFeedSkeleton serves to the Bluesky app, but with full post
    views attached, plus any scalar per-post fields the generator stored (as `meta`).
    """
    import requests as _rq
    try:
        feed = UserFeeds.get_or_none((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        if not feed:
            return jsonify({'error': 'Feed not found'}), 404
        limit = max(1, min(request.args.get('limit', 25, type=int), 50))
        start = max(0, request.args.get('cursor', 0, type=int))
        row = UserFeed.select().where(
            (UserFeed.user == user) & ((UserFeed.name == feed.id) | (UserFeed.name == 'personal'))
        ).order_by(UserFeed.updated_at.desc()).first()
        if not row:
            return jsonify({'posts': [], 'total': 0, 'generated_at': None, 'cursor': None})
        data = row.get_posts()
        items = data.get('posts', []) if isinstance(data, dict) else (data or [])
        generated_at = data.get('generated_at') if isinstance(data, dict) else None
        page = items[start:start + limit]
        uris, meta = [], {}
        for it in page:
            u = it.get('uri') if isinstance(it, dict) else it
            if not isinstance(u, str):
                continue
            uris.append(u)
            if isinstance(it, dict):
                meta[u] = {k: v for k, v in it.items()
                           if k != 'uri' and isinstance(v, (str, int, float, bool)) and len(str(v)) < 300}
        hydrated = {}
        for i in range(0, len(uris), 25):
            r = _rq.get('https://public.api.bsky.app/xrpc/app.bsky.feed.getPosts',
                        params=[('uris', u) for u in uris[i:i + 25]], timeout=15)
            if r.ok:
                for p in r.json().get('posts', []):
                    hydrated[p['uri']] = p
        out = [{'post': hydrated[u], 'meta': meta.get(u, {})} for u in uris if u in hydrated]
        nxt = start + limit
        return jsonify({'posts': out, 'total': len(items), 'generated_at': generated_at,
                        'cursor': str(nxt) if nxt < len(items) else None})
    except Exception as e:
        logger.error(f"Error fetching feed posts: {e}", exc_info=True)
        return jsonify({'error': 'Failed to fetch feed posts'}), 500


_EXPLAIN_CACHE = {}

_EXPLAIN_SYSTEM = (
    "You explain why one post appears in a user's custom social media feed. "
    "The feed is built from rules the user wrote themselves, not from their clicks. "
    "Be concrete and plain. Ground every claim in the post text and the rules given. "
    "Never claim to know the exact internal score or the user's behaviour. "
    "Reply with JSON only, in this shape: "
    '{"story": "one sentence, at most 25 words, saying what the post is about",'
    ' "themes": [{"name": "1-2 words", "pct": 0-100}] (exactly 3, how strongly each theme shows in the post),'
    ' "signals": [{"strength": "strong|medium|supporting", "title": "at most 6 words",'
    ' "detail": "at most 25 words", "rule": "exact rule text it relates to, or null"}] (2 to 4),'
    ' "matched_rules": [{"rule": "exact rule text", "relation": "matches|conflicts|none",'
    ' "note": "at most 15 words"}] (one entry per rule given),'
    ' "without": {"verdict": "likely|unlikely|uncertain",'
    ' "text": "at most 40 words: if the matching rules were removed, would this post probably still appear?",'
    ' "depends_on": ["up to 3 short phrases"]}}'
)


def _clean_explanation(raw, rule_texts):
    """Validate and clamp the model's explanation so the frontend can trust its shape."""
    def clip(v, n):
        return str(v or '').strip()[:n]

    themes = []
    for t in (raw.get('themes') or [])[:4]:
        try:
            pct = max(0, min(100, int(round(float(t.get('pct', 0))))))
        except Exception:
            continue
        name = clip(t.get('name'), 30)
        if name:
            themes.append({'name': name, 'pct': pct})

    signals = []
    for g in (raw.get('signals') or [])[:4]:
        strength = g.get('strength') if g.get('strength') in ('strong', 'medium', 'supporting') else 'supporting'
        rule = g.get('rule') if g.get('rule') in rule_texts else None
        title = clip(g.get('title'), 80)
        if title:
            signals.append({'strength': strength, 'title': title, 'detail': clip(g.get('detail'), 240), 'rule': rule})

    by_rule = {}
    for m in raw.get('matched_rules') or []:
        if m.get('rule') in rule_texts and m['rule'] not in by_rule:
            rel = m.get('relation') if m.get('relation') in ('matches', 'conflicts', 'none') else 'none'
            by_rule[m['rule']] = {'rule': m['rule'], 'relation': rel, 'note': clip(m.get('note'), 160)}
    rules_out = [by_rule.get(t, {'rule': t, 'relation': 'none', 'note': ''}) for t in rule_texts]

    w = raw.get('without') or {}
    verdict = w.get('verdict') if w.get('verdict') in ('likely', 'unlikely', 'uncertain') else 'uncertain'
    return {
        'story': clip(raw.get('story'), 240),
        'themes': themes[:3],
        'signals': signals,
        'matched_rules': rules_out,
        'without': {
            'verdict': verdict,
            'text': clip(w.get('text'), 360),
            'depends_on': [clip(d, 60) for d in (w.get('depends_on') or [])[:3] if clip(d, 60)],
        },
    }


@app.route('/api/user/feeds/<feed_id>/posts/explain', methods=['POST', 'OPTIONS'])
@limiter.limit("20 per minute")
@require_auth
def explain_feed_post(user, feed_id):
    """Explain why one post is in a generated feed.

    `facts` are things the server really has: the post's stored position, the ranking weights used,
    candidate counts, and the post's own stats. `explanation` is a model's judgement of the post against
    the feed's rules and sources. It is an estimate, not the stored score (the generator doesn't keep one).
    """
    import json as _json
    import requests as _rq
    from datetime import datetime, timezone
    from server import config as _cfg
    from server.curator_agent import _get_openai_client
    try:
        uri = (request.get_json(silent=True) or {}).get('uri')
        if not isinstance(uri, str) or not uri.startswith('at://'):
            return jsonify({'error': 'A post uri is required'}), 400
        feed = UserFeeds.get_or_none((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        if not feed:
            return jsonify({'error': 'Feed not found'}), 404
        row = UserFeed.select().where(
            (UserFeed.user == user) & ((UserFeed.name == feed.id) | (UserFeed.name == 'personal'))
        ).order_by(UserFeed.updated_at.desc()).first()
        if not row:
            return jsonify({'error': 'This feed has not been generated yet'}), 404
        data = row.get_posts()
        items = data.get('posts', []) if isinstance(data, dict) else (data or [])
        info = data if isinstance(data, dict) else {}
        idx = next((i for i, it in enumerate(items)
                    if (it.get('uri') if isinstance(it, dict) else it) == uri), None)
        if idx is None:
            return jsonify({'error': 'That post is not in this feed'}), 404
        rec = items[idx] if isinstance(items[idx], dict) else {}

        cache_key = (str(feed.id), uri, info.get('generated_at'))
        if cache_key in _EXPLAIN_CACHE:
            return jsonify(_EXPLAIN_CACHE[cache_key])

        prefs = feed.get_preferences() or {}
        rules = []
        for key in ('preferences', 'exclusions'):
            for r in prefs.get(key, []) or []:
                if r.get('enabled', True) and r.get('content'):
                    rules.append({'text': str(r['content'])[:300], 'level': r.get('importance')})
        sources = [s.label for s in FeedSources.select().where(FeedSources.feed == feed).order_by(FeedSources.order_index)
                   if getattr(s, 'is_enabled', True)]

        post = {}
        r = _rq.get('https://public.api.bsky.app/xrpc/app.bsky.feed.getPosts', params=[('uris', uri)], timeout=15)
        if r.ok and r.json().get('posts'):
            post = r.json()['posts'][0]
        record = post.get('record') or {}
        text = (record.get('text') or '')[:1200]
        alts = [im.get('alt', '') for im in ((post.get('embed') or {}).get('images') or [])][:4]
        created = record.get('createdAt') or post.get('indexedAt')
        age_hours = None
        try:
            age_hours = round((datetime.now(timezone.utc) - datetime.fromisoformat(created.replace('Z', '+00:00'))).total_seconds() / 3600, 1)
        except Exception:
            pass
        likes, reposts, replies = post.get('likeCount') or 0, post.get('repostCount') or 0, post.get('replyCount') or 0

        facts = {
            'position': idx + 1, 'total': len(items),
            'weights': info.get('ranking_weights'),
            'total_candidates': info.get('total_candidates'), 'filtered_candidates': info.get('filtered_candidates'),
            'generated_at': info.get('generated_at'),
            'age_hours': age_hours, 'likes': likes, 'reposts': reposts, 'replies': replies,
            'engagement': likes + 3 * reposts + 2 * replies,
            'rules': rules, 'sources': sources,
            'recorded': {k: v for k, v in list(rec.items())[:12]
                         if k != 'uri' and isinstance(v, (str, int, float, bool)) and len(str(v)) < 200},
        }

        explanation, error = None, None
        try:
            client = _get_openai_client()
            resp = client.chat.completions.create(
                model=_cfg.MODEL_NAME, temperature=0.2, response_format={'type': 'json_object'},
                messages=[
                    {'role': 'system', 'content': _EXPLAIN_SYSTEM},
                    {'role': 'user', 'content': _json.dumps({
                        'feed_name': feed.name, 'rules': rules, 'sources': sources,
                        'post': {'author': (post.get('author') or {}).get('handle'), 'text': text,
                                 'image_alt_text': alts, 'age_hours': age_hours,
                                 'likes': likes, 'reposts': reposts, 'replies': replies},
                        'position_in_feed': idx + 1, 'feed_size': len(items)})},
                ])
            explanation = _clean_explanation(_json.loads(resp.choices[0].message.content), [x['text'] for x in rules])
        except Exception as e:
            logger.warning(f"Explain model call failed: {e}")
            error = 'The model explanation is unavailable right now.'

        out = {'facts': facts, 'explanation': explanation, 'estimated': True, 'explanation_error': error}
        if explanation:
            if len(_EXPLAIN_CACHE) > 500:
                _EXPLAIN_CACHE.clear()
            _EXPLAIN_CACHE[cache_key] = out
        return jsonify(out)
    except Exception as e:
        logger.error(f"Error explaining post: {e}", exc_info=True)
        return jsonify({'error': 'Failed to explain this post'}), 500


# User preferences endpoints
@app.route('/api/user/preferences', methods=['GET', 'OPTIONS'])
@require_auth
def get_user_preferences(user):
    try:
        user_prefs, created = UserPreferences.get_or_create(user=user)
        return jsonify({
            'success': True,
            'preferences': user_prefs.get_preferences()
        })
    except Exception as e:
        logger.error(f"Error fetching user preferences: {str(e)}")
        return jsonify({'error': 'Failed to fetch preferences'}), 500

@app.route('/api/user/preferences', methods=['POST'])
@require_auth
def update_user_preferences(user):
    data = request.json
    if not data or 'preferences' not in data:
        return jsonify({'error': 'Invalid request, "preferences" field is required'}), 400
    
    preferences = data.get('preferences')
    
    try:
        with db.atomic():
            user_prefs, created = UserPreferences.get_or_create(user=user)
            user_prefs.set_preferences(preferences)
            user_prefs.save()
        
        return jsonify({
            'success': True,
            'message': 'Preferences updated successfully'
        })
    except Exception as e:
        logger.error(f"Error updating user preferences: {str(e)}")
        return jsonify({'error': 'Failed to update preferences'}), 500

@app.route('/api/user/feeds', methods=['GET', 'OPTIONS'])
@require_auth
def get_user_feeds(user):
    """Get all feeds for a user."""
    try:
        feeds = []
        user_feeds = UserFeeds.select().where(UserFeeds.user == user).order_by(UserFeeds.created_at)
        
        for feed in user_feeds:
            # Get sources for this feed
            sources = []
            feed_sources = FeedSources.select().where(FeedSources.feed == feed).order_by(FeedSources.order_index)
            
            for source in feed_sources:
                sources.append({
                    'id': str(source.id),
                    'type': source.source_type,
                    'label': source.source_label,
                    'config': source.get_config(),
                    'order_index': source.order_index,
                    'is_enabled': source.is_enabled
                })
            
            # Get schedule information from FeedSchedule table
            schedule = FeedSchedule.get_or_none(FeedSchedule.feed == feed)
            schedule_info = {
                'enabled': True,
                'type': 'daily',
                'time': '01:00',
                'timezone': 'UTC'
            }
            
            if schedule:
                schedule_info = {
                    'enabled': schedule.enabled,
                    'type': 'daily',
                    'time': schedule.regeneration_time,
                    'timezone': schedule.timezone
                }
            
            # Check for last generation timestamp
            last_generated_at = None
            try:
                # Look for generated feed data (currently using 'personal' name, but should use feed.id)
                user_feed = UserFeed.select().where(
                    (UserFeed.user == user) & 
                    ((UserFeed.name == 'personal') | (UserFeed.name == feed.id))
                ).order_by(UserFeed.updated_at.desc()).first()
                
                if user_feed:
                    feed_posts = user_feed.get_posts()
                    if isinstance(feed_posts, dict) and 'generated_at' in feed_posts:
                        last_generated_at = feed_posts['generated_at']
                    elif user_feed.updated_at:
                        # Fallback to updated_at if no generated_at in posts data
                        last_generated_at = user_feed.updated_at.isoformat() if hasattr(user_feed.updated_at, 'isoformat') else str(user_feed.updated_at)
            except Exception as e:
                logger.warning(f"Could not get last generation time for feed {feed.id}: {str(e)}")
            
            feeds.append({
                'id': feed.id,
                'name': feed.name,
                'is_active': feed.is_active,
                'sources': sources,
                'preferences': feed.get_preferences(),
                'schedule': schedule_info,
                'digest': {
                    'subscribed': getattr(feed, 'digest_subscribed', False),
                    'frequency': getattr(feed, 'digest_frequency', 'weekly'),
                    'post_count': getattr(feed, 'digest_post_count', 15),
                    'delivery_time': getattr(feed, 'digest_delivery_time', '09:00'),
                    'last_sent': feed.digest_last_sent.isoformat() if getattr(feed, 'digest_last_sent', None) and hasattr(feed.digest_last_sent, 'isoformat') else None,
                    'next_send': feed.digest_next_send.isoformat() if getattr(feed, 'digest_next_send', None) and hasattr(feed.digest_next_send, 'isoformat') else None,
                },
                'created_at': feed.created_at.isoformat() if hasattr(feed.created_at, 'isoformat') else str(feed.created_at),
                'updated_at': feed.updated_at.isoformat() if hasattr(feed.updated_at, 'isoformat') else str(feed.updated_at),
                'last_generated_at': last_generated_at
            })
        
        return jsonify({
            'success': True,
            'feeds': feeds
        })
    except Exception as e:
        logger.error(f"Error fetching user feeds: {str(e)}")
        return jsonify({'error': 'Failed to fetch user feeds'}), 500

@app.route('/api/user/feeds', methods=['POST'])
@require_auth
def create_user_feed(user):
    """Create a new feed for a user."""
    data = request.json
    if not data or 'name' not in data:
        return jsonify({'error': 'Invalid request, "name" field is required'}), 400
    
    try:
        from server.feed_api import calculate_next_run_time
        import uuid
        
        feed_name = data.get('name')
        sources = data.get('sources', [])
        preferences = data.get('preferences', {"preferences": [], "exclusions": []})
        # Default to enabled scheduling at 1 AM in user's timezone
        schedule = data.get('schedule', {"enabled": True, "type": "daily", "time": "01:00"})
        user_timezone = data.get('timezone', user.timezone if hasattr(user, 'timezone') else 'UTC')
        digest_settings = data.get('digest') or {}
        
        # Generate unique feed ID
        feed_id = f"{user.did}_{uuid.uuid4().hex[:8]}"
        
        with db.atomic():
            # Create the feed
            new_feed = UserFeeds.create(
                id=feed_id,
                user=user,
                name=feed_name,
                is_active=False,  # New feeds start inactive
                preferences_json=json.dumps(preferences),
                digest_subscribed=bool(digest_settings.get('subscribed', False)),
                digest_frequency=digest_settings.get('frequency', 'weekly'),
                digest_post_count=int(digest_settings.get('post_count', 15)),
                digest_delivery_time=digest_settings.get('delivery_time', '09:00'),
            )
            
            # Create sources for the feed
            for i, source in enumerate(sources):
                FeedSources.create(
                    feed=new_feed,
                    source_type=source.get('type', 'following'),
                    source_label=source.get('label', 'Untitled Source'),
                    source_config=json.dumps(source.get('config', {})),
                    order_index=i,
                    is_enabled=source.get('is_enabled', True)
                )
            
            # Create schedule entry - enabled by default at 1 AM
            regeneration_time = schedule.get('time', '01:00')
            days_of_week = 'mon,tue,wed,thu,fri,sat,sun'
            
            # Calculate next run time
            next_run = calculate_next_run_time(regeneration_time, days_of_week, user_timezone)
            
            # Create schedule for this specific feed
            FeedSchedule.create(
                feed=new_feed,
                user=user,
                enabled=schedule.get('enabled', True),
                regeneration_time=regeneration_time,
                days_of_week=days_of_week,
                timezone=user_timezone,
                next_run=next_run,
                updated_at=datetime.now(timezone.utc)
            )
        
        logger.info(f"Created new feed '{feed_name}' for user {user.did} with scheduling enabled at {schedule.get('time', '01:00')} {user_timezone}")
        return jsonify({
            'success': True,
            'feed_id': feed_id,
            'message': 'Feed created successfully'
        })
    except Exception as e:
        logger.error(f"Error creating user feed: {str(e)}")
        return jsonify({'error': 'Failed to create feed'}), 500

@app.route('/api/user/feeds/<feed_id>', methods=['PUT'])
@require_auth
def update_user_feed(user, feed_id):
    """Update an existing feed."""
    data = request.json
    if not data:
        return jsonify({'error': 'Invalid request'}), 400
    
    try:
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return jsonify({'error': 'Feed not found'}), 404
        
        with db.atomic():
            # Update feed properties
            if 'name' in data:
                feed.name = data['name']
            
            if 'is_active' in data:
                # If setting this feed as active, deactivate others
                if data['is_active']:
                    UserFeeds.update(is_active=False).where(
                        (UserFeeds.user == user) & (UserFeeds.id != feed_id)
                    ).execute()
                feed.is_active = data['is_active']
            
            if 'preferences' in data:
                feed.set_preferences(data['preferences'])

            if 'digest' in data and isinstance(data['digest'], dict):
                digest = data['digest']
                if 'subscribed' in digest:
                    feed.digest_subscribed = bool(digest['subscribed'])
                if 'frequency' in digest:
                    feed.digest_frequency = digest['frequency']
                if 'post_count' in digest:
                    feed.digest_post_count = int(digest['post_count'])
                if 'delivery_time' in digest:
                    feed.digest_delivery_time = digest['delivery_time']
            
            # Update sources if provided
            if 'sources' in data:
                # Delete existing sources
                FeedSources.delete().where(FeedSources.feed == feed).execute()
                
                # Create new sources
                for i, source in enumerate(data['sources']):
                    FeedSources.create(
                        feed=feed,
                        source_type=source.get('type', 'following'),
                        source_label=source.get('label', 'Untitled Source'),
                        source_config=json.dumps(source.get('config', {})),
                        order_index=i,
                        is_enabled=source.get('is_enabled', True)
                    )
            
            feed.save()
        
        logger.info(f"Updated feed {feed_id} for user {user.did}")
        return jsonify({
            'success': True,
            'message': 'Feed updated successfully'
        })
    except Exception as e:
        logger.error(f"Error updating user feed: {str(e)}")
        return jsonify({'error': 'Failed to update feed'}), 500

@app.route('/api/user/feeds/<feed_id>', methods=['DELETE'])
@require_auth
def delete_user_feed(user, feed_id):
    """Delete a feed."""
    try:
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return jsonify({'error': 'Feed not found'}), 404
        
        # Check if this is the user's only feed
        user_feed_count = UserFeeds.select().where(UserFeeds.user == user).count()
        if user_feed_count <= 1:
            return jsonify({'error': 'Cannot delete the last feed'}), 400
        
        with db.atomic():
            # If deleting the active feed, activate another one
            if feed.is_active:
                other_feed = UserFeeds.select().where(
                    (UserFeeds.user == user) & (UserFeeds.id != feed_id)
                ).first()
                if other_feed:
                    other_feed.is_active = True
                    other_feed.save()
            
            # Delete sources (will cascade due to foreign key)
            FeedSources.delete().where(FeedSources.feed == feed).execute()
            
            # Delete schedule (will cascade due to foreign key, but being explicit)
            FeedSchedule.delete().where(FeedSchedule.feed == feed).execute()
            
            # Delete the feed
            feed.delete_instance()
        
        logger.info(f"Deleted feed {feed_id} for user {user.did}")
        return jsonify({
            'success': True,
            'message': 'Feed deleted successfully'
        })
    except Exception as e:
        logger.error(f"Error deleting user feed: {str(e)}")
        return jsonify({'error': 'Failed to delete feed'}), 500


# Email digest endpoints

def _feed_digest_payload(feed: UserFeeds):
    return {
        'subscribed': feed.digest_subscribed,
        'frequency': feed.digest_frequency,
        'post_count': feed.digest_post_count,
        'delivery_time': feed.digest_delivery_time,
        'last_sent': feed.digest_last_sent.isoformat() if feed.digest_last_sent and hasattr(feed.digest_last_sent, 'isoformat') else None,
        'next_send': feed.digest_next_send.isoformat() if feed.digest_next_send and hasattr(feed.digest_next_send, 'isoformat') else None,
    }


@app.route('/api/user/email', methods=['POST', 'OPTIONS'])
@require_auth
def set_user_email(user):
    data = request.json or {}
    email = (data.get('email') or '').strip().lower()
    if '@' not in email:
        return jsonify({'error': 'invalid email'}), 400
    with db.atomic():
        user.email = email
        user.save()
    return jsonify({'success': True, 'email': user.email})


@app.route('/api/user/feeds/<feed_id>/digest', methods=['GET', 'OPTIONS'])
@require_auth
def get_feed_digest(user, feed_id):
    try:
        feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
    except UserFeeds.DoesNotExist:
        return jsonify({'error': 'Feed not found'}), 404
    return jsonify({'success': True, 'digest': _feed_digest_payload(feed), 'email': user.email or ''})


@app.route('/api/user/feeds/<feed_id>/digest/subscribe', methods=['POST', 'OPTIONS'])
@require_auth
def subscribe_feed_digest(user, feed_id):
    data = request.json or {}
    try:
        feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
    except UserFeeds.DoesNotExist:
        return jsonify({'error': 'Feed not found'}), 404

    email = (data.get('email') or user.email or '').strip().lower()
    if '@' not in email:
        return jsonify({'error': 'email required'}), 400

    from server.email_digest_service import compute_next_send

    with db.atomic():
        if user.email != email:
            user.email = email
        user.email_digest_subscribed = True
        user.save()

        feed.digest_subscribed = True
        feed.digest_frequency = data.get('frequency', feed.digest_frequency or 'weekly')
        feed.digest_post_count = int(data.get('post_count', feed.digest_post_count or 15))
        feed.digest_delivery_time = data.get('delivery_time', feed.digest_delivery_time or '09:00')
        tz = data.get('timezone') or user.timezone or 'UTC'
        feed.digest_next_send = compute_next_send(
            datetime.now(timezone.utc),
            feed.digest_frequency,
            feed.digest_delivery_time,
            tz,
            f'{user.did}:{feed.id}',
        )
        feed.save()

    return jsonify({'success': True, 'digest': _feed_digest_payload(feed)})


@app.route('/api/user/feeds/<feed_id>/digest/unsubscribe', methods=['POST', 'OPTIONS'])
@require_auth
def unsubscribe_feed_digest(user, feed_id):
    try:
        feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
    except UserFeeds.DoesNotExist:
        return jsonify({'error': 'Feed not found'}), 404
    with db.atomic():
        feed.digest_subscribed = False
        feed.digest_next_send = None
        feed.save()
        still_subbed = UserFeeds.select().where(
            (UserFeeds.user == user) & (UserFeeds.digest_subscribed == True)
        ).exists()
        if not still_subbed:
            user.email_digest_subscribed = False
            user.save()
    return jsonify({'success': True})


@app.route('/api/user/feeds/<feed_id>/digest/send-now', methods=['POST', 'OPTIONS'])
@require_auth
def send_feed_digest_now(user, feed_id):
    try:
        feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
    except UserFeeds.DoesNotExist:
        return jsonify({'error': 'Feed not found'}), 404
    if not feed.digest_subscribed or not user.email:
        return jsonify({'error': 'Feed not subscribed or no email on account'}), 400

    def _go():
        try:
            from server.email_digest_service import send_scheduled_digest_for_feed
            send_scheduled_digest_for_feed(user.did, feed.id)
        except Exception as e:
            logger.error(f"send-now failed: {e}")

    threading.Thread(target=_go, daemon=True).start()
    return jsonify({'success': True, 'message': 'Digest send started'})


@app.route('/api/user/email-digest/unsubscribe/<token>', methods=['GET', 'POST'])
def unsubscribe_via_email_token(token):
    session = EmailDigestSession.get_or_none(EmailDigestSession.token == token)
    if not session:
        return jsonify({'error': 'invalid or expired token'}), 404
    with db.atomic():
        if session.feed_id:
            feed = UserFeeds.get_or_none((UserFeeds.id == session.feed_id) & (UserFeeds.user == session.user))
            if feed:
                feed.digest_subscribed = False
                feed.digest_next_send = None
                feed.save()
        still_subbed = UserFeeds.select().where(
            (UserFeeds.user == session.user) & (UserFeeds.digest_subscribed == True)
        ).exists()
        if not still_subbed:
            digest_user = session.user
            digest_user.email_digest_subscribed = False
            digest_user.save()
    return jsonify({'success': True, 'message': 'You have been unsubscribed'})


@app.route('/digest/<token>', methods=['GET'])
def view_digest(token):
    session = EmailDigestSession.get_or_none(EmailDigestSession.token == token)
    if not session:
        return jsonify({'error': 'not found'}), 404
    try:
        posts = json.loads(session.posts_json) if isinstance(session.posts_json, str) else session.posts_json
    except Exception:
        posts = []
    try:
        categories = json.loads(session.categories_json) if session.categories_json else []
    except Exception:
        categories = []
    return jsonify({
        'feed_id': session.feed_id,
        'feed_name': session.feed_name,
        'posts': posts,
        'categories': categories,
        'sent_at': session.sent_at.isoformat() if session.sent_at and hasattr(session.sent_at, 'isoformat') else None,
        'week_start': session.week_start.isoformat() if session.week_start and hasattr(session.week_start, 'isoformat') else None,
        'week_end': session.week_end.isoformat() if session.week_end and hasattr(session.week_end, 'isoformat') else None,
    })


@app.route('/digest/<token>/why', methods=['GET'])
def why_am_i_seeing_this(token):
    post_uri = request.args.get('post', '')
    session = EmailDigestSession.get_or_none(EmailDigestSession.token == token)
    if not session:
        return jsonify({'error': 'not found'}), 404
    try:
        posts = json.loads(session.posts_json) if isinstance(session.posts_json, str) else session.posts_json
    except Exception:
        posts = []
    match = next((p for p in posts if p.get('uri') == post_uri), None)
    if not match:
        return jsonify({'error': 'post not found in digest'}), 404
    return jsonify({
        'post_uri': post_uri,
        'author': match.get('author', {}),
        'signals': match.get('_why_signals') or {},
        'category': match.get('_category'),
        'explanation': {
            'relevance_priority': match.get('_relevance_priority'),
            'engagement_score': match.get('_engagement_score'),
            'ranking_type': match.get('_ranking_type'),
            'source': match.get('_source'),
        },
    })


@app.route('/api/email-feedback/<token>', methods=['GET', 'POST'])
def email_feedback_token(token):
    action = request.args.get('action', '').strip().lower()
    if not action:
        return 'Missing required ?action= parameter.', 400

    def _feedback_page(message):
        return f'''<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Got it</title></head>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
             background:#f9fafb;display:flex;align-items:center;justify-content:center;
             min-height:100vh;margin:0;">
  <div style="background:#fff;border-radius:12px;padding:40px 32px;max-width:440px;
              text-align:center;box-shadow:0 1px 4px rgba(0,0,0,0.08);">
    <div style="font-size:36px;margin-bottom:16px;">✓</div>
    <p style="font-size:16px;color:#1a1a1a;line-height:1.5;margin:0;">{message}</p>
  </div>
</body></html>''', 200, {'Content-Type': 'text/html'}

    row = EmailFeedbackToken.get_or_none(EmailFeedbackToken.token == token)
    if not row:
        return _feedback_page("This feedback link is invalid or has expired.")

    if row.processed:
        return _feedback_page("You've already submitted feedback for this post — your preferences are up to date.")

    body = request.get_json(silent=True) or {}
    reason = body.get('reason') or request.args.get('reason')

    with db.atomic():
        row.feedback_type = action
        if reason:
            row.feedback_reason = reason
        row.processed = True
        row.processed_at = datetime.now(timezone.utc)
        row.save()

    message = "Thanks — your feedback has been recorded."
    try:
        if row.feed_id:
            feed = UserFeeds.get_or_none((UserFeeds.id == row.feed_id) & (UserFeeds.user == row.user))
            if feed:
                hint = (row.post_text or '')[:80].strip()
                category = (row.post_category or '').strip()
                author = (row.post_author or '').strip()

                if action in ('less_topic', 'not_interested', 'wrong_category', 'less'):
                    # Include category name so feed_ranker's category-based exclusion can match it
                    cat_tag = f' [{category}]' if category else ''
                    exclusion_content = f"less{cat_tag}: {hint}"
                    prefs = feed.get_preferences()
                    prefs.setdefault('exclusions', []).append({
                        'id': f'fb-{row.token[:8]}',
                        'content': exclusion_content,
                        'enabled': True,
                        '_source': 'in_email_feedback',
                    })
                    feed.set_preferences(prefs)
                    feed.save()
                    if action == 'less_topic':
                        topic = f'"{category}"' if category else 'this topic'
                        message = f"Got it — we've added {topic} to your exclusions. Your next digest will have fewer posts like this."
                    else:
                        message = f"Got it — we've added this post's content to your exclusions. You won't see posts like this again."

                elif action in ('more_topic', 'more_author', 'more'):
                    # Include category name so feed_ranker can boost matching posts
                    cat_tag = f' [{category}]' if category else ''
                    preference_content = f"more{cat_tag}: {hint}"
                    prefs = feed.get_preferences()
                    prefs.setdefault('preferences', []).append({
                        'id': f'fb-{row.token[:8]}',
                        'content': preference_content,
                        'enabled': True,
                        '_source': 'in_email_feedback',
                    })
                    feed.set_preferences(prefs)
                    feed.save()
                    if action == 'more_topic':
                        topic = f'"{category}"' if category else 'this topic'
                        message = f"Got it — we've added {topic} to your preferences. Your next digest will include more posts like this."
                    elif action == 'more_author':
                        handle = f"@{author}" if author else "this author"
                        message = f"Got it — we've added {handle} to your preferences. You'll see more posts from them in future digests."

                elif action == 'less_author' and author:
                    prefs = feed.get_preferences()
                    prefs.setdefault('exclusions', []).append({
                        'id': f'fb-{row.token[:8]}',
                        'content': f"posts from @{author}",
                        'enabled': True,
                        '_source': 'in_email_feedback',
                    })
                    feed.set_preferences(prefs)
                    feed.save()
                    message = f"Got it — we've added @{author} to your exclusions. Their posts won't appear in future digests."

    except Exception as e:
        logger.warning(f"Could not apply in-email feedback to preferences: {e}")

    return _feedback_page(message)


def _require_admin_secret():
    """Check for ADMIN_SECRET header. Returns error response or None if authorized."""
    admin_secret = os.environ.get('ADMIN_SECRET')
    if not admin_secret:
        return jsonify({'error': 'Admin endpoints are disabled (ADMIN_SECRET not configured)'}), 403
    provided = request.headers.get('X-Admin-Secret', '')
    if not provided or not _secrets.compare_digest(provided, admin_secret):
        return jsonify({'error': 'Unauthorized'}), 403
    return None


@app.route('/api/diagnostic/openai', methods=['GET'])
def check_openai_config():
    """Diagnostic endpoint to check if OpenAI is correctly configured"""
    auth_err = _require_admin_secret()
    if auth_err:
        return auth_err
    try:
        from server import config
        import openai
        
        # Check config values
        openai_config = {
            "provider": "azure" if getattr(config, 'USE_AZURE', False) else ("openai" if getattr(config, 'USE_OPENAI', False) else "disabled"),
            "azure_endpoint": getattr(config, 'AZURE_OPENAI_ENDPOINT', None),
            "api_version": getattr(config, 'OPENAI_API_VERSION', None),
            "deployment_or_model": getattr(config, 'MODEL_NAME', None),
            "has_api_key": bool(getattr(config, 'AZURE_OPENAI_KEY', None) or getattr(config, 'OPENAI_API_KEY', None)),
            "ai_enabled": config.AI_ENABLED
        }
        
        logger.info(f"OpenAI configuration: {openai_config}")
        
        # If OpenAI is not enabled, return the configuration
        if not config.AI_ENABLED:
            return jsonify({
                "status": "disabled",
                "message": "OpenAI integration is disabled in configuration",
                "config": openai_config,
                "test_result": None
            })
        
        # Test authentication with a simple request
        client = (openai.AzureOpenAI(
                    api_key=config.AZURE_OPENAI_KEY,
                    api_version=config.OPENAI_API_VERSION,
                    azure_endpoint=config.AZURE_OPENAI_ENDPOINT
                 ) if getattr(config, 'USE_AZURE', False) else
                 openai.OpenAI(
                    api_key=config.OPENAI_API_KEY,
                    base_url=(getattr(config, 'OPENAI_BASE_URL', None) or None)
                 ))
        
        logger.info(f"Testing OpenAI connection to provider={openai_config['provider']}")
        
        # Make a simple test request
        response = client.chat.completions.create(
            model=config.MODEL_NAME,
            messages=[
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Hello, this is a test message. Respond with 'OpenAI test successful'"}
            ],
            max_tokens=20
        )
        
        result = response.choices[0].message.content.strip()
        logger.info(f"OpenAI test response: {result}")
        
        return jsonify({
            "status": "enabled",
            "message": "OpenAI integration is enabled and connection was tested",
            "config": openai_config,
            "test_result": result
        })
    
    except Exception as e:
        logger.error(f"Error testing OpenAI configuration: {e}", exc_info=True)
        return jsonify({
            "status": "error",
            "message": "Error testing OpenAI configuration",
            "config": openai_config if 'openai_config' in locals() else "Not available",
            "test_result": None
        }), 500

@app.route('/api/suggest_topics', methods=['POST', 'OPTIONS'])
@limiter.limit("5 per minute")
@require_auth
def api_suggest_topics(_user):
    data = request.json
    logger.info(f"suggest_topics endpoint called with data: {data}")
    
    if not data:
        logger.error("Invalid request: missing request body")
        return jsonify({'error': 'Invalid request, missing request body'}), 400
    
    # Extract preferences and exclusions, handling both string arrays and arrays of objects with content property
    raw_preferences = data.get('preferences', [])
    raw_exclusions = data.get('exclusions', [])
    existing_topics = data.get('existingTopics', [])
    
    logger.info(f"Raw preferences received: {raw_preferences}")
    logger.info(f"Raw exclusions received: {raw_exclusions}")
    logger.info(f"Existing topics received: {existing_topics}")
    
    # Convert to strings if they are objects
    preferences = []
    for pref in raw_preferences:
        if isinstance(pref, dict) and 'content' in pref:
            preferences.append(pref['content'])
        elif isinstance(pref, str):
            preferences.append(pref)
    
    exclusions = []
    for excl in raw_exclusions:
        if isinstance(excl, dict) and 'content' in excl:
            exclusions.append(excl['content'])
        elif isinstance(excl, str):
            exclusions.append(excl)
    
    logger.info(f"Processed preferences: {preferences}")
    logger.info(f"Processed exclusions: {exclusions}")
    logger.info(f"Topic suggestion request with {len(preferences)} preferences, {len(exclusions)} exclusions, and {len(existing_topics)} existing topics")
    
    try:
        # Get topic suggestions from the eliciter agent
        topics = suggest_topics(preferences, exclusions, existing_topics)
        
        # Validate the topics structure
        logger.info(f"Generated topics: {topics}")
        
        # Ensure topics have required fields (name, percentage, color)
        for topic in topics:
            if 'name' not in topic:
                logger.error(f"Topic missing 'name' field: {topic}")
                topic['name'] = "Unknown Topic"
            if 'percentage' not in topic:
                logger.error(f"Topic missing 'percentage' field: {topic}")
                topic['percentage'] = 5  # Default percentage
            if 'color' not in topic:
                logger.warning(f"Topic missing 'color' field: {topic}")
                topic['color'] = "bg-gray-500"  # Default color
        
        # Return the suggested topics
        response_data = {'topics': topics}
        logger.info(f"Returning response: {response_data}")
        return jsonify(response_data)
    except Exception as e:
        logger.error(f"Error in suggest_topics endpoint: {e}", exc_info=True)
        return jsonify({'error': 'Failed to generate topic suggestions'}), 500

@app.route('/api/diagnostic/welcome_post', methods=['GET'])
def check_welcome_post():
    """Diagnostic endpoint to check if the welcome post is accessible"""
    auth_err = _require_admin_secret()
    if auth_err:
        return auth_err
    from server.algos.user_feed import DEFAULT_POST_URI
    
    logger.info(f"Checking welcome post: {DEFAULT_POST_URI}")
    
    try:
        # Try to parse the post URI
        parts = DEFAULT_POST_URI.split('/')
        if len(parts) < 5:
            return jsonify({
                'success': False,
                'error': 'Invalid post URI format',
                'uri': DEFAULT_POST_URI,
                'parsed': parts
            })
            
        # Extract DID and post ID
        did = parts[2] if len(parts) > 2 else "unknown"
        post_id = parts[-1] if len(parts) > 3 else "unknown"
        
        return jsonify({
            'success': True,
            'uri': DEFAULT_POST_URI,
            'did': did,
            'post_id': post_id,
            'message': 'Post URI format is valid. This does not check if the post actually exists.'
        })
        
    except Exception as e:
        logger.error(f"Error checking welcome post: {e}")
        return jsonify({
            'success': False,
            'error': 'Failed to check welcome post',
            'uri': DEFAULT_POST_URI
        }), 500

@app.route('/api/user/suggestions', methods=['POST', 'OPTIONS'])
@require_auth
def get_user_suggestions(user):
    try:
        suggestions = get_suggestions_from_likes(user.did)
        return jsonify({
            'success': True,
            'suggestions': suggestions
        })
    except Exception as e:
        logger.error(f"Error in user suggestions endpoint: {e}", exc_info=True)
        return jsonify({'error': 'Failed to generate suggestions'}), 500

# Scheduler monitoring endpoints
@app.route('/api/scheduler/status', methods=['GET'])
def scheduler_status():
    """Get current scheduler status"""
    auth_err = _require_admin_secret()
    if auth_err:
        return auth_err
    try:
        scheduler = get_scheduler()
        status = scheduler.get_status()
        
        return jsonify({
            'success': True,
            'scheduler': status
        })
    except Exception as e:
        logger.error(f"Error getting scheduler status: {e}")
        return jsonify({
            'success': False,
            'error': 'Failed to get scheduler status'
        }), 500

@app.route('/api/scheduler/trigger', methods=['POST'])
def trigger_scheduler_check():
    """Manually trigger a scheduler check (for testing)"""
    auth_err = _require_admin_secret()
    if auth_err:
        return auth_err
    try:
        scheduler = get_scheduler()
        
        if not scheduler.enabled:
            return jsonify({
                'success': False,
                'error': 'Scheduler is disabled via environment variable'
            }), 400
            
        if not scheduler.running:
            return jsonify({
                'success': False,
                'error': 'Scheduler is not running'
            }), 400
        
        # Manually trigger a check
        scheduler._check_due_schedules()
        
        return jsonify({
            'success': True,
            'message': 'Scheduler check triggered manually'
        })
    except Exception as e:
        logger.error(f"Error triggering scheduler check: {e}")
        return jsonify({
            'success': False,
            'error': 'Failed to trigger scheduler check'
        }), 500

@app.route('/api/generate-feed-from-description', methods=['POST', 'OPTIONS'])
@limiter.limit("5 per minute")
@require_auth
def generate_feed_from_description_api(user):
    """Generate a complete feed configuration from a user's textual description."""
    data = request.json
    if not data or 'description' not in data:
        return jsonify({'error': 'Description is required'}), 400
    
    description = data['description'].strip()
    if not description:
        return jsonify({'error': 'Description cannot be empty'}), 400
    
    if len(description) < 10:
        return jsonify({'error': 'Description must be at least 10 characters long'}), 400
    
    if len(description) > 1000:
        return jsonify({'error': 'Description must be less than 1000 characters'}), 400
    
    try:
        from server.planner_agent import generate_feed_from_description
        
        logger.info(f"Generating feed from description for user {user.did}")
        logger.info(f"Description: {description[:100]}{'...' if len(description) > 100 else ''}")
        
        # Extract existing sources from all user's feeds to avoid duplicates
        existing_sources = []
        try:
            user_feeds = UserFeeds.select().where(UserFeeds.user == user)
            for feed in user_feeds:
                feed_sources = FeedSources.select().where(FeedSources.feed == feed)
                for source in feed_sources:
                    existing_sources.append({
                        'type': source.source_type,
                        'label': source.source_label,
                        'config': source.get_config()
                    })
            
            logger.info(f"Found {len(existing_sources)} existing sources across {len(user_feeds)} feeds")
        except Exception as e:
            logger.warning(f"Could not extract existing sources: {str(e)}")
            existing_sources = []
        
        # Generate the feed configuration with existing sources for deduplication
        feed_config = generate_feed_from_description(description, existing_sources)
        
        logger.info(f"Successfully generated feed config for user {user.did}")
        logger.info(f"Generated feed: '{feed_config['name']}' with {len(feed_config['sources'])} sources")
        
        return jsonify({
            'success': True,
            'feed_config': feed_config,
            'stats': {
                'sources_count': len(feed_config.get('sources', [])),
                'preferences_count': len(feed_config.get('prioritize_preferences', [])),
                'exclusions_count': len(feed_config.get('exclude_preferences', []))
            }
        })
        
    except Exception as e:
        logger.error(f"Error generating feed from description for user {user.did}: {str(e)}")
        return jsonify({'error': 'Failed to generate feed configuration'}), 500


@app.route('/api/user/feeds/<feed_id>/suggest-sources', methods=['POST', 'OPTIONS'])
@require_auth
def suggest_feed_sources(user, feed_id):
    """Get source suggestions for a feed based on preferences and existing sources."""
    try:
        from server.planner_agent import create_source_suggestions
        
        # Get the feed and verify ownership
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return jsonify({'error': 'Feed not found'}), 404
        
        # Get current preferences
        preferences = feed.get_preferences()
        
        # Get existing sources from CURRENT feed only to avoid suggesting duplicates
        existing_sources = []
        try:
            # Only get sources from the current feed being edited
            feed_sources = FeedSources.select().where(FeedSources.feed == feed).order_by(FeedSources.order_index)
            for source in feed_sources:
                existing_sources.append({
                    'type': source.source_type,
                    'label': source.source_label,
                    'config': source.get_config()
                })
            
            logger.info(f"Found {len(existing_sources)} existing sources in current feed {feed_id} for deduplication")
        except Exception as e:
            logger.warning(f"Could not extract current feed sources for deduplication: {str(e)}")
        
        # Get suggestion parameters from request
        data = request.json or {}
        limit = data.get('limit', 4)
        priority_preferences = data.get('priority_preferences', [])  # New/modified preferences to prioritize
        
        logger.info(f"Getting source suggestions for feed {feed_id} with {len(existing_sources)} existing sources")
        if priority_preferences:
            logger.info(f"Prioritizing {len(priority_preferences)} newly added/modified preferences")
        
        # Get suggestions from planner agent with priority preferences
        suggestions = create_source_suggestions(
            user_preferences=preferences,
            existing_sources=existing_sources,
            limit=limit,
            description="",
            priority_preferences=priority_preferences  # Pass priority preferences
        )
        
        logger.info(f"Generated {len(suggestions)} source suggestions for feed {feed_id}")
        
        return jsonify({
            'success': True,
            'suggestions': suggestions,
            'current_sources_count': len(existing_sources),
            'preferences_count': len(preferences.get('preferences', [])),
            'exclusions_count': len(preferences.get('exclusions', []))
        })
        
    except Exception as e:
        logger.error(f"Error getting source suggestions for feed {feed_id}: {str(e)}")
        return jsonify({'error': 'Failed to get source suggestions'}), 500

@app.route('/api/search/actors', methods=['GET', 'OPTIONS'])
def search_actors():
    """Search for Bluesky actors/accounts"""
    # Handle preflight requests
    if request.method == 'OPTIONS':
        return '', 204
    
    query = request.args.get('q', '').strip()
    limit = min(int(request.args.get('limit', 10)), 20)  # Max 20 results
    
    if not query or len(query) < 2:
        return jsonify({'actors': []}), 200
    
    try:
        from atproto import Client
        
        # Create unauthenticated client for public search
        client = Client()
        
        # Log that we're making an unauthenticated API call
        logger.info(f"[API-CALL] About to call search_actors - Using UNAUTHENTICATED client (public search)")
        
        # Search for actors using the AT Protocol API
        response = client.app.bsky.actor.search_actors(
            params={
                'q': query,
                'limit': limit
            }
        )
        
        # Format the results
        actors = []
        for actor in response.actors:
            actors.append({
                'did': actor.did,
                'handle': actor.handle,
                'display_name': actor.display_name or actor.handle,
                'description': actor.description or '',
                'avatar': actor.avatar or '',
                'follower_count': getattr(actor, 'followers_count', 0),
                'verified': getattr(actor, 'verified', False)
            })
        
        return jsonify({'actors': actors}), 200
        
    except Exception as e:
        logger.error(f"Error searching actors: {str(e)}")
        return jsonify({'error': 'Failed to search actors'}), 500

@app.route('/api/user/feeds/<feed_id>/toggle', methods=['PUT', 'OPTIONS'])
@require_auth
def toggle_feed_item(user, feed_id):
    """Toggle enabled state of a source, preference, or exclusion."""
    data = request.json
    if not data or 'item_type' not in data or 'item_id' not in data:
        return jsonify({'error': 'Invalid request - item_type and item_id required'}), 400
    
    item_type = data['item_type']  # 'source', 'preference', 'exclusion'
    item_id = data['item_id']
    
    try:
        try:
            feed = UserFeeds.get((UserFeeds.id == feed_id) & (UserFeeds.user == user))
        except UserFeeds.DoesNotExist:
            return jsonify({'error': 'Feed not found'}), 404
        
        if item_type == 'source':
            # Toggle source enabled state
            try:
                source = FeedSources.get((FeedSources.id == item_id) & (FeedSources.feed == feed))
                source.is_enabled = not source.is_enabled
                source.save()
                logger.info(f"Toggled source {item_id} enabled state to {source.is_enabled}")
                return jsonify({
                    'success': True,
                    'enabled': source.is_enabled,
                    'message': f"Source {'enabled' if source.is_enabled else 'disabled'}"
                })
            except FeedSources.DoesNotExist:
                return jsonify({'error': 'Source not found'}), 404
                
        elif item_type in ['preference', 'exclusion']:
            # Toggle preference or exclusion enabled state
            pref_type = 'preferences' if item_type == 'preference' else 'exclusions'
            new_enabled = feed.toggle_preference_enabled(item_id, pref_type)
            
            if new_enabled is None:
                return jsonify({'error': f'{item_type.title()} not found'}), 404
            
            return jsonify({
                'success': True,
                'enabled': new_enabled,
                'message': f"{item_type.title()} {'enabled' if new_enabled else 'disabled'}"
            })
        else:
            return jsonify({'error': 'Invalid item_type. Must be source, preference, or exclusion'}), 400
            
    except Exception as e:
        logger.error(f"Error toggling {item_type} {item_id}: {str(e)}")
        return jsonify({'error': f'Failed to toggle {item_type}'}), 500


@app.route('/api/search/discovered-content', methods=['GET', 'OPTIONS'])
def search_discovered_content():
    """Search feeds and lists from blueskydirectory.com with intelligent relevance scoring."""
    if request.method == 'OPTIONS':
        return '', 204

    try:
        query = request.args.get('q', '').strip()
        content_type = request.args.get('type', '').strip()  # 'feed', 'list', 'starter-pack' or empty for all
        limit = min(int(request.args.get('limit', 50)), 100)  # Cap at 100 results
        
        if not query:
            return jsonify({'error': 'Query parameter "q" is required'}), 400
        
        if len(query) < 2:
            return jsonify({'error': 'Query must be at least 2 characters'}), 400

        # Process the search query into terms
        query_lower = query.lower().strip()
        
        # Check for phrase search (quoted text)
        phrase_matches = re.findall(r'"([^"]+)"', query_lower)
        if phrase_matches:
            query_terms = phrase_matches
            is_phrase_search = True
        else:
            # Split into individual terms
            terms = re.findall(r'\b\w+\b', query_lower)
            query_terms = [term for term in terms if len(term) >= 2]
            is_phrase_search = False
        
        if not query_terms:
            return jsonify({'error': 'No valid search terms found'}), 400

        # Build basic search conditions
        search_conditions = []
        
        # Simple OR search across name and description for any of the terms
        basic_conditions = []
        for term in query_terms:
            basic_conditions.append(DiscoveredContent.name.contains(term))
            basic_conditions.append(DiscoveredContent.description.contains(term))
        
        if basic_conditions:
            combined_condition = basic_conditions[0]
            for condition in basic_conditions[1:]:
                combined_condition = combined_condition | condition
            search_conditions.append(combined_condition)
        
        # Add content type filter if specified
        if content_type and content_type in ['feed', 'list', 'starter-pack']:
            search_conditions.append(DiscoveredContent.content_type == content_type)
        
        # Get potential matches from database
        if search_conditions:
            base_query = DiscoveredContent.select()
            for condition in search_conditions:
                base_query = base_query.where(condition)
            potential_results = base_query.limit(limit * 2)
        else:
            potential_results = DiscoveredContent.select().limit(limit)
        
        # Calculate relevance scores and rank results
        scored_results = []
        for item in potential_results:
            score = 0
            name = (item.name or '').lower()
            description = (item.description or '').lower()
            
            # Basic scoring logic
            for term in query_terms:
                term_lower = term.lower()
                
                # Name matches (highest weight)
                if term_lower in name:
                    if name == term_lower:
                        score += 100  # Exact match
                    elif name.startswith(term_lower):
                        score += 50   # Starts with term
                    else:
                        score += 20   # Contains term
                
                # Description matches (lower weight)
                if term_lower in description:
                    score += 5
            
            # Popularity boost for starter packs
            if item.content_type == 'starter-pack' and hasattr(item, 'uses_count') and item.uses_count and item.uses_count > 0:
                score = score * (1 + math.log10(item.uses_count) * 0.05)
            
            if score > 0:
                scored_results.append((item, score))
        
        # Sort by relevance score (highest first)
        scored_results.sort(key=lambda x: x[1], reverse=True)
        
        # Take top results up to limit
        top_results = scored_results[:limit]
        
        # Format results
        items = []
        for item, score in top_results:
            item_data = {
                'id': item.id,
                'name': item.name,
                'description': item.description,
                'bsky_url': item.bsky_url,
                'content_type': item.content_type,
                'icon_url': item.icon_url,
                'source': item.source,
                '_relevance_score': round(score, 2)  # Include score for debugging
            }
            
            # Add starter pack specific fields
            if item.content_type == 'starter-pack':
                item_data['uses_count'] = getattr(item, 'uses_count', None)
                item_data['size'] = getattr(item, 'size', None)
            
            items.append(item_data)
        
        return jsonify({
            'success': True,
            'data': {
                'results': items,
                'total': len(items),
                'query': query,
                'processed_terms': query_terms,
                'is_phrase_search': is_phrase_search,
                'content_type': content_type or 'all'
            }
        })

    except Exception as e:
        logger.error(f"Error searching discovered content: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'error': 'Internal server error'
        }), 500

@app.route('/api/metadata/feed', methods=['POST'])
def get_feed_metadata():
    """Get feed metadata from Bluesky API"""
    try:
        data = request.get_json()
        url = data.get('url')
        
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        
        # Convert to AT URI
        from server.planner_agent import convert_bluesky_url_to_at_uri
        feed_uri = convert_bluesky_url_to_at_uri(url)
        
        # Get Bluesky client
        from server.explorer_agent import get_bluesky_client
        client = get_bluesky_client()
        
        # Try to get a sample from the feed to extract basic information
        logger.info(f"Attempting to get feed sample for URI: {feed_uri}")
        try:
            # Log active authentication before API call
            account_info = get_authenticated_account_info(client)
            logger.info(f"[API-CALL] About to call get_feed for metadata - Authenticated as: handle={account_info['handle']}, did={account_info['did']}")
            
            # Use the working feed API from explorer_agent
            feed_result = client.app.bsky.feed.get_feed(params={"feed": feed_uri, "limit": 1})
            logger.info(f"✅ Successfully got response from get_feed")
            
            # Extract feed name from URI as fallback
            feed_name = feed_uri.split('/')[-1].replace('-', ' ').title()
            
            # Try to get creator handle from the URI
            creator_handle = None
            if '//' in feed_uri and '/' in feed_uri.split('//')[1]:
                did_part = feed_uri.split('//')[1].split('/')[0]
                if did_part.startswith('did:'):
                    # For now, we can't easily reverse-resolve DID to handle
                    # But we can extract it from the original URL if available
                    creator_handle = "Unknown"  # We'll improve this later
            
            return jsonify({
                'name': feed_name,
                'description': None,  # Not available from get_feed API
                'avatar': None,       # Not available from get_feed API
                'creator': creator_handle,
                'uri': feed_uri
            })
            
        except Exception as api_error:
            logger.error(f"❌ Error calling get_feed: {str(api_error)}")
            
            # Fallback: extract basic info from URI
            feed_name = feed_uri.split('/')[-1].replace('-', ' ').title()
            
            return jsonify({
                'name': feed_name,
                'description': None,
                'avatar': None,
                'creator': None,
                'uri': feed_uri
            })
        
    except Exception as e:
        logger.error(f"Error fetching feed metadata: {e}")
        return jsonify({'error': 'Failed to fetch feed metadata'}), 500

@app.route('/api/metadata/list', methods=['POST'])
def get_list_metadata():
    """Get list metadata from Bluesky API"""
    try:
        data = request.get_json()
        url = data.get('url')
        
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        
        # Convert to AT URI
        from server.planner_agent import convert_bluesky_url_to_at_uri
        list_uri = convert_bluesky_url_to_at_uri(url)
        
        # Get Bluesky client
        from server.explorer_agent import get_bluesky_client
        client = get_bluesky_client()
        
        # Try to fetch list metadata
        try:
            # Log active authentication before API call
            account_info = get_authenticated_account_info(client)
            logger.info(f"[API-CALL] About to call get_list for metadata - Authenticated as: handle={account_info['handle']}, did={account_info['did']}")
            
            response = client.app.bsky.graph.get_list(params={"list": list_uri})
            list_data = response.list
            
            return jsonify({
                'name': list_data.name,
                'description': getattr(list_data, 'description', None),
                'avatar': getattr(list_data, 'avatar', None),
                'creator': list_data.creator.handle,
                'uri': list_data.uri,
                'memberCount': getattr(list_data, 'list_item_count', None)
            })
        except Exception as api_error:
            logger.error(f"❌ Error calling get_list: {str(api_error)}")
            
            # Fallback: extract basic info from URI
            list_name = list_uri.split('/')[-1].replace('-', ' ').title()
            
            return jsonify({
                'name': list_name,
                'description': None,
                'avatar': None,
                'creator': None,
                'uri': list_uri,
                'memberCount': None
            })
        
    except Exception as e:
        logger.error(f"Error fetching list metadata: {e}")
        return jsonify({'error': 'Failed to fetch list metadata'}), 500

@app.route('/api/metadata/starter-pack', methods=['POST'])
def get_starter_pack_metadata():
    """Get starter pack metadata from Bluesky API"""
    try:
        data = request.get_json()
        url = data.get('url')
        
        if not url:
            return jsonify({'error': 'URL is required'}), 400
        
        # Convert to AT URI
        from server.planner_agent import convert_bluesky_url_to_at_uri
        pack_uri = convert_bluesky_url_to_at_uri(url)
        
        # Get Bluesky client
        from server.explorer_agent import get_bluesky_client
        client = get_bluesky_client()
        
        # Try to fetch starter pack metadata
        try:
            # Log active authentication before API call
            account_info = get_authenticated_account_info(client)
            logger.info(f"[API-CALL] About to call get_starter_pack for metadata - Authenticated as: handle={account_info['handle']}, did={account_info['did']}")
            
            response = client.app.bsky.graph.get_starter_pack(params={"starterPack": pack_uri})
            pack = response.starter_pack
            
            return jsonify({
                'name': pack.record.name,
                'description': getattr(pack.record, 'description', None),
                'creator': pack.creator.handle,
                'uri': pack.uri,
                'memberCount': len(getattr(pack, 'list_items_sample', []))
            })
        except Exception:
            # Fallback: extract basic info from URI
            pack_name = pack_uri.split('/')[-1].replace('-', ' ').title()
            
            return jsonify({
                'name': pack_name,
                'description': None,
                'creator': None,
                'uri': pack_uri,
                'memberCount': None
            })
        
    except Exception as e:
        # Final fallback: extract name from original URL
        pack_name = url.split('/')[-1].replace('-', ' ').title() if url else "Starter Pack"
        return jsonify({
            'name': pack_name,
            'description': None,
            'creator': None,
            'uri': url,
            'memberCount': None
        })
