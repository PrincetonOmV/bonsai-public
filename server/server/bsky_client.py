"""
Unified Bluesky client factory.

Provides:
- ``get_authenticated_client()`` -- SDK Client via app-password
- ``pds_xrpc_get()`` -- direct DPoP-authenticated XRPC calls via OAuth tokens
- ``has_oauth_session()`` -- check whether a user has stored OAuth tokens
"""

import json
import os
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional
from urllib.parse import urlencode

from atproto import Client

from server import config
from server.database import OAuthSession, db
from server.encryption import decrypt_value, encrypt_value
from server.logger import logger

_app_password_client_cache: Optional[Client] = None


class BlueskyAuthRequired(Exception):
    """Raised when a user-scoped call cannot proceed because the user has no
    usable Bluesky credentials (no app password, no valid OAuth session).

    Callers should treat this as a clean ``auth_required`` failure rather
    than falling back to environment service-account credentials.
    """

    def __init__(self, user_did: Optional[str] = None):
        self.user_did = user_did
        super().__init__(f"Bluesky re-authentication required for {user_did}")


# ---------------------------------------------------------------------------
# Per-DID OAuth refresh serialization
# ---------------------------------------------------------------------------

_refresh_locks_registry_lock = threading.Lock()
_refresh_locks: dict = {}


def _get_refresh_lock(user_did: str) -> threading.Lock:
    with _refresh_locks_registry_lock:
        lock = _refresh_locks.get(user_did)
        if lock is None:
            lock = threading.Lock()
            _refresh_locks[user_did] = lock
        return lock


# ---------------------------------------------------------------------------
# OAuth session helpers
# ---------------------------------------------------------------------------

def has_oauth_session(user_did: str) -> bool:
    """Check whether a user has a stored OAuth session."""
    return OAuthSession.get_or_none(OAuthSession.did == user_did) is not None


def oauth_session_has_write(user_did: str) -> bool:
    """Return True when the stored OAuth session grants PDS write access.

    Use this before attempting writes (e.g. creating ``app.bsky.feed.generator``
    records) on behalf of an OAuth-authenticated user. Sessions from before
    the granted-scope migration return False until the user re-authenticates.
    """
    session = OAuthSession.get_or_none(OAuthSession.did == user_did)
    return session is not None and session.has_write_scope()


def _session_needs_refresh(session: OAuthSession) -> bool:
    if not session.token_expires_at:
        return False
    expires_at = session.token_expires_at
    if isinstance(expires_at, str):
        expires_at = datetime.fromisoformat(expires_at.replace('Z', '+00:00'))
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc) + timedelta(minutes=2)


def _do_refresh(session: OAuthSession) -> dict:
    """Perform the OAuth token refresh and persist the new tokens. Caller
    must hold the per-DID refresh lock. Returns the post-refresh session
    dict with plaintext tokens — the caller does not need to re-decrypt."""
    from server.atproto_oauth import refresh_tokens
    from authlib.jose import JsonWebKey

    dpop_private_jwk = decrypt_value(session.dpop_private_jwk)
    old_refresh_token = decrypt_value(session.refresh_token)

    jwk_path = config.OAUTH_CLIENT_SECRET_JWK_PATH
    with open(jwk_path, 'r') as f:
        client_secret_jwk = JsonWebKey.import_key(json.loads(f.read()))

    token_body, new_nonce = refresh_tokens(
        oauth_session={
            'authserver_url': session.authserver_url,
            'dpop_private_jwk': dpop_private_jwk,
            'dpop_authserver_nonce': session.dpop_authserver_nonce,
            'refresh_token': old_refresh_token,
        },
        client_id=config.OAUTH_CLIENT_ID,
        client_secret_jwk=client_secret_jwk,
    )

    new_access_token = token_body['access_token']
    new_refresh_token = token_body.get('refresh_token', old_refresh_token)
    expires_in = token_body.get('expires_in', 3600)

    # Only overwrite granted_scope when the auth server reports it on refresh;
    # otherwise keep what we captured at the original token exchange.
    refreshed_scope = token_body.get('scope')

    with db.atomic():
        session.access_token = encrypt_value(new_access_token)
        if token_body.get('refresh_token'):
            session.refresh_token = encrypt_value(new_refresh_token)
        session.dpop_authserver_nonce = new_nonce
        session.token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        if refreshed_scope:
            session.granted_scope = refreshed_scope
        session.updated_at = datetime.now(timezone.utc)
        session.save()

    logger.info(f"Refreshed OAuth tokens for {session.did}")

    return {
        'did': session.did,
        'access_token': new_access_token,
        'refresh_token': new_refresh_token,
        'dpop_private_jwk': dpop_private_jwk,
        'dpop_authserver_nonce': new_nonce,
        'dpop_pds_nonce': session.dpop_pds_nonce,
        'authserver_url': session.authserver_url,
        'pds_url': session.pds_url,
    }


def _get_oauth_session_dict(user_did: str) -> Optional[dict]:
    """Load and decrypt an OAuth session, refreshing tokens if needed.

    Returns a plain dict suitable for ``pds_authed_request``, or ``None``
    when the session is missing or transiently unusable.

    On a permanent refresh failure (the auth server rejects the refresh
    token) the OAuth session row is deleted: subsequent callers see no
    session and the user must re-authenticate.
    """
    session = OAuthSession.get_or_none(OAuthSession.did == user_did)
    if session is None:
        return None

    if _session_needs_refresh(session):
        from server.atproto_oauth import (
            OAuthRefreshPermanentError,
            OAuthRefreshTransientError,
        )

        with _get_refresh_lock(user_did):
            session = OAuthSession.get_or_none(OAuthSession.did == user_did)
            if session is None:
                return None
            if _session_needs_refresh(session):
                try:
                    return _do_refresh(session)
                except OAuthRefreshPermanentError as e:
                    logger.warning(
                        f"OAuth session for {user_did} invalidated by auth server "
                        f"({e}); deleting row, user must re-authenticate"
                    )
                    OAuthSession.delete().where(OAuthSession.did == user_did).execute()
                    return None
                except OAuthRefreshTransientError as e:
                    logger.warning(
                        f"OAuth token refresh transient failure for {user_did}: {e}; "
                        "will retry on next call"
                    )
                    return None
                except Exception as e:
                    logger.warning(f"OAuth token refresh failed for {user_did}: {e}")
                    return None

    return {
        'did': user_did,
        'access_token': decrypt_value(session.access_token),
        'refresh_token': decrypt_value(session.refresh_token),
        'dpop_private_jwk': decrypt_value(session.dpop_private_jwk),
        'dpop_authserver_nonce': session.dpop_authserver_nonce,
        'dpop_pds_nonce': session.dpop_pds_nonce,
        'authserver_url': session.authserver_url,
        'pds_url': session.pds_url,
    }


# ---------------------------------------------------------------------------
# Direct XRPC via OAuth DPoP tokens
# ---------------------------------------------------------------------------

def pds_xrpc_get(user_did: str, nsid: str, params: Optional[dict] = None) -> Optional[dict]:
    """Make a GET XRPC call to the user's PDS using their OAuth tokens.

    Handles token refresh, URL construction, and nonce persistence.
    Returns the parsed JSON response, or None if no OAuth session exists.
    Raises on HTTP errors so callers can detect failures and fall back.
    """
    from server.atproto_oauth import pds_authed_request

    session_dict = _get_oauth_session_dict(user_did)
    if session_dict is None:
        return None

    pds_url = session_dict['pds_url']
    url = f"{pds_url}/xrpc/{nsid}"
    if params:
        url += f"?{urlencode({k: v for k, v in params.items() if v is not None})}"

    logger.info(f"[OAUTH-XRPC] {nsid} for {user_did} via DPoP → {pds_url}")
    resp, new_pds_nonce = pds_authed_request("GET", url, session_dict)

    if new_pds_nonce and new_pds_nonce != session_dict.get('dpop_pds_nonce', ''):
        try:
            OAuthSession.update(
                dpop_pds_nonce=new_pds_nonce,
                updated_at=datetime.now(timezone.utc),
            ).where(OAuthSession.did == user_did).execute()
        except Exception:
            pass

    if resp.status_code == 200:
        logger.info(f"[OAUTH-XRPC] {nsid} succeeded ({resp.status_code})")
    else:
        logger.warning(f"[OAUTH-XRPC] {nsid} returned {resp.status_code}: {resp.text[:200]}")

    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# SDK Client (app-password only -- SDK doesn't support DPoP)
# ---------------------------------------------------------------------------

def _get_app_password_client(
    handle: Optional[str] = None,
    password: Optional[str] = None,
) -> Client:
    """
    Get a client authenticated via app password.

    When called without arguments, uses ``USER_HANDLE`` / ``USER_PASSWORD``
    from the environment and caches the client instance.
    """
    global _app_password_client_cache

    if handle and password:
        client = Client()
        client.login(handle, password)
        logger.info(f"Logged in as {handle} (explicit credentials)")
        return client

    if _app_password_client_cache is not None:
        return _app_password_client_cache

    env_handle = config.USER_HANDLE
    env_password = config.USER_PASSWORD
    if not env_handle or not env_password:
        raise ValueError(
            "No Bluesky credentials available. Set USER_HANDLE / USER_PASSWORD "
            "in .env, or log in via OAuth."
        )

    client = Client()
    client.login(env_handle, env_password)
    logger.info(f"Logged in as {env_handle} (from environment)")
    _app_password_client_cache = client
    return client


def get_authenticated_client(
    user_did: Optional[str] = None,
    user_handle: Optional[str] = None,
    user_password: Optional[str] = None,
) -> Client:
    """
    Get an authenticated Bluesky SDK client.

    Resolution order:
    1. Explicit handle/password (if provided)
    2. Environment-level app password (USER_HANDLE / USER_PASSWORD)

    Note: the SDK Client does not support DPoP tokens, so OAuth sessions
    cannot be used here. Use ``pds_xrpc_get`` for OAuth-authenticated calls.
    """
    if user_handle and user_password:
        return _get_app_password_client(user_handle, user_password)

    return _get_app_password_client()


def reset_client_cache():
    """Reset the cached app-password client (e.g. after credential rotation)."""
    global _app_password_client_cache
    _app_password_client_cache = None
