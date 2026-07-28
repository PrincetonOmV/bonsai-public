import os
import secrets
from typing import Dict, Any, Optional, Tuple
from datetime import datetime, timezone, timedelta

import jwt

from server.database import User, UserPreferences, db
from server.logger import logger
from server.encryption import encrypt_value
from atproto import DidInMemoryCache, IdResolver, verify_jwt as verify_atproto_jwt

_env_session_secret = os.environ.get('SESSION_SECRET')
if not _env_session_secret:
    logger.warning("SESSION_SECRET not set -- generating a random key. "
                    "Sessions will not survive restarts. Set SESSION_SECRET in .env for production.")
SESSION_SECRET = _env_session_secret or secrets.token_hex(32)
SESSION_TOKEN_EXPIRY_HOURS = int(os.environ.get('SESSION_TOKEN_EXPIRY_HOURS', '72'))
SESSION_ALGORITHM = 'HS256'

_CACHE = DidInMemoryCache()
_ID_RESOLVER = IdResolver(cache=_CACHE)


class UserAuthError(Exception):
    """Exception raised for authentication errors."""
    pass


def create_session_token(did: str, handle: str) -> str:
    """Create a server-signed JWT session token for the authenticated user."""
    payload = {
        'sub': did,
        'handle': handle,
        'iat': datetime.now(timezone.utc),
        'exp': datetime.now(timezone.utc) + timedelta(hours=SESSION_TOKEN_EXPIRY_HOURS),
    }
    return jwt.encode(payload, SESSION_SECRET, algorithm=SESSION_ALGORITHM)


def verify_session_token(token: str) -> Optional[Dict[str, Any]]:
    """Verify and decode a server-signed session token. Returns the payload or None."""
    try:
        payload = jwt.decode(token, SESSION_SECRET, algorithms=[SESSION_ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        logger.info("Session token expired")
        return None
    except jwt.InvalidTokenError as e:
        logger.warning(f"Invalid session token: {e}")
        return None


def register_user(did: str, handle: str, bluesky_handle: str = None, bluesky_password: str = None) -> User:
    """Register a new user or update existing user information."""
    try:
        encrypted_pw = encrypt_value(bluesky_password) if bluesky_password else None
        with db.atomic():
            user, created = User.get_or_create(
                did=did,
                defaults={
                    'handle': handle,
                    'bluesky_handle': bluesky_handle,
                    'bluesky_password': encrypted_pw,
                    'created_at': datetime.now(timezone.utc),
                    'last_login': datetime.now(timezone.utc)
                }
            )
            
            if not created:
                user.handle = handle
                if bluesky_handle:
                    user.bluesky_handle = bluesky_handle
                if bluesky_password:
                    user.bluesky_password = encrypted_pw
                user.last_login = datetime.now(timezone.utc)
                user.save()
                
            UserPreferences.get_or_create(user=user)
            return user
    except Exception as e:
        logger.error(f"Error registering user {did}: {e}")
        raise UserAuthError(f"Failed to register user: {e}")


def validate_user_auth(request) -> Tuple[bool, Optional[User], str]:
    """
    Validate user authentication from the request.
    Checks (in order): HttpOnly session cookie, then Authorization: Bearer header.
    """
    token = None

    # 1) HttpOnly cookie (primary)
    cookie_token = request.cookies.get('session')
    if cookie_token:
        token = cookie_token

    # 2) Bearer header (fallback for API clients / mobile)
    if not token:
        auth_header = request.headers.get('Authorization', '')
        if auth_header.startswith('Bearer '):
            token = auth_header[7:]

    if not token:
        return False, None, "Authentication required"

    payload = verify_session_token(token)
    if not payload:
        return False, None, "Invalid or expired session"

    did = payload.get('sub')
    if not did:
        return False, None, "Malformed session token"

    try:
        user = User.get(User.did == did)
        user.last_login = datetime.now(timezone.utc)
        user.save()
        return True, user, ""
    except User.DoesNotExist:
        return False, None, "User not registered"


def verify_bluesky_jwt(jwt_token: str, client_did: str = None) -> Optional[str]:
    """
    Verify a Bluesky JWT token and extract the user's DID.
    
    Tries AT Protocol inter-service verification first. If that fails (e.g. for
    session tokens from createSession), validates the token against the Bluesky
    PDS by calling ``getSession``.

    Args:
        jwt_token: The JWT token to verify
        client_did: The DID provided by the client (cross-checked against the PDS response)
        
    Returns:
        Optional[str]: The user's DID if valid, None otherwise
    """
    # 1) Try full AT Protocol inter-service verification (works for feed-generator auth)
    try:
        jwt_data = verify_atproto_jwt(jwt_token, _ID_RESOLVER.did.resolve_atproto_key)
        if jwt_data.iss:
            logger.info(f"AT Proto JWT verification successful for DID: {jwt_data.iss}")
            return jwt_data.iss
    except Exception:
        pass  # Expected for session tokens -- fall through to PDS validation

    # 2) Validate session tokens by calling the Bluesky PDS.
    #    The PDS is the authority -- if the token is forged, the PDS rejects it.
    import requests
    try:
        resp = requests.get(
            "https://bsky.social/xrpc/com.atproto.server.getSession",
            headers={"Authorization": f"Bearer {jwt_token}"},
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            pds_did = data.get("did")
            if pds_did and pds_did.startswith("did:"):
                if client_did and pds_did != client_did:
                    logger.warning(f"PDS DID ({pds_did}) does not match client DID ({client_did})")
                    return None
                logger.info(f"PDS session validation successful for DID: {pds_did}")
                return pds_did
        logger.warning(f"PDS session validation failed with status {resp.status_code}")
        return None
    except Exception as e:
        logger.warning(f"PDS validation request failed: {e}")
        return None
