"""
AT Protocol OAuth 2.0 (DPoP) implementation for Bonsai.

Implements the confidential-client BFF pattern following the official
python-oauth-web-app cookbook from bluesky-social/cookbook.

Key references:
  - https://atproto.com/specs/oauth
  - https://github.com/bluesky-social/cookbook/tree/main/python-oauth-web-app
"""

import json
import time
import hashlib
import base64
import urllib.request
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

from authlib.jose import JsonWebKey, jwt as authlib_jwt
from authlib.common.security import generate_token
from authlib.oauth2.rfc7636 import create_s256_code_challenge

from server.atproto_security import is_safe_origin, is_safe_url, safe_get, safe_post
from server.logger import logger


# OAuth scopes. ``transition:generic`` is the legacy app-password equivalent —
# the only scope that grants PDS writes (e.g. creating app.bsky.feed.generator
# records) until atproto ships fine-grained scopes.
SCOPE_ATPROTO = "atproto"
SCOPE_TRANSITION_GENERIC = "transition:generic"
DEFAULT_SCOPE = f"{SCOPE_ATPROTO} {SCOPE_TRANSITION_GENERIC}"


def scope_includes_write(scope: Optional[str]) -> bool:
    """Return True if the given OAuth scope string grants PDS write access."""
    if not scope:
        return False
    return SCOPE_TRANSITION_GENERIC in scope.split()


# ---------------------------------------------------------------------------
# Authorization Server discovery
# ---------------------------------------------------------------------------

def resolve_identity_to_pds(handle_or_did: str) -> Tuple[str, str]:
    """
    Resolve a Bluesky handle or DID to a (did, pds_url) pair.

    Uses the public Bluesky API for handle resolution, then the PLC
    directory or did:web resolution for the PDS endpoint.
    """
    if handle_or_did.startswith("did:"):
        did = handle_or_did
    else:
        resp = safe_get("https://bsky.social/xrpc/com.atproto.identity.resolveHandle",
                        params={"handle": handle_or_did})
        resp.raise_for_status()
        did = resp.json()["did"]

    def _extract_pds(doc: dict) -> str:
        for svc in doc.get("service", []):
            if svc.get("type") == "AtprotoPersonalDataServer":
                return svc["serviceEndpoint"]
        raise ValueError(f"No PDS found in DID document for {did}")

    if did.startswith("did:plc:"):
        resp = safe_get(f"https://plc.directory/{did}")
        resp.raise_for_status()
        pds_url = _extract_pds(resp.json())
    elif did.startswith("did:web:"):
        domain = did.replace("did:web:", "")
        resp = safe_get(f"https://{domain}/.well-known/did.json")
        resp.raise_for_status()
        pds_url = _extract_pds(resp.json())
    else:
        raise ValueError(f"Unsupported DID method: {did}")

    if not is_safe_origin(pds_url):
        raise ValueError(f"Unsafe PDS service endpoint for {did}")

    return did, pds_url.rstrip("/")


def resolve_pds_authserver(pds_url: str) -> str:
    """Resolve a PDS URL to its OAuth authorization server URL."""
    if not is_safe_origin(pds_url):
        raise ValueError("PDS URL must be a safe HTTPS origin")
    resp = safe_get(f"{pds_url}/.well-known/oauth-protected-resource")
    resp.raise_for_status()
    if resp.status_code != 200:
        raise ValueError("PDS OAuth metadata must return HTTP 200")

    servers = resp.json().get("authorization_servers")
    if not isinstance(servers, list) or len(servers) != 1:
        raise ValueError("PDS OAuth metadata must declare exactly one authorization server")

    authserver_url = servers[0]
    if not isinstance(authserver_url, str) or not is_safe_origin(authserver_url):
        raise ValueError("Authorization server URL must be a safe HTTPS origin")
    return authserver_url.rstrip("/")


def fetch_authserver_meta(authserver_url: str) -> dict:
    """Fetch and validate authorization server metadata."""
    if not is_safe_origin(authserver_url):
        raise ValueError("Authorization server URL must be a safe HTTPS origin")
    resp = safe_get(f"{authserver_url}/.well-known/oauth-authorization-server")
    resp.raise_for_status()
    if resp.status_code != 200:
        raise ValueError("Authorization server metadata must return HTTP 200")

    meta = resp.json()
    _validate_authserver_meta(meta, authserver_url)
    return meta


def _validate_authserver_meta(obj: dict, url: str) -> None:
    """Validate authorization server metadata against AT Protocol requirements."""
    if not isinstance(obj, dict):
        raise ValueError("Authorization server metadata must be a JSON object")
    if not is_safe_origin(url):
        raise ValueError("Authorization server metadata URL is unsafe")

    issuer = obj.get("issuer")
    if not isinstance(issuer, str) or not is_safe_origin(issuer):
        raise ValueError("Authorization server issuer must be a safe HTTPS origin")
    if issuer.rstrip("/") != url.rstrip("/"):
        raise ValueError("Authorization server issuer does not match metadata origin")

    required_endpoint_fields = (
        "authorization_endpoint",
        "token_endpoint",
        "pushed_authorization_request_endpoint",
    )
    for field in required_endpoint_fields:
        endpoint = obj.get(field)
        if not isinstance(endpoint, str) or not is_safe_url(endpoint):
            raise ValueError(f"Authorization server metadata has unsafe {field}")

    optional_endpoint_fields = ("revocation_endpoint",)
    for field in optional_endpoint_fields:
        endpoint = obj.get(field)
        if endpoint is not None and (
            not isinstance(endpoint, str) or not is_safe_url(endpoint)
        ):
            raise ValueError(f"Authorization server metadata has unsafe {field}")

    requirements = (
        ("response_types_supported", "code"),
        ("grant_types_supported", "authorization_code"),
        ("grant_types_supported", "refresh_token"),
        ("code_challenge_methods_supported", "S256"),
        ("token_endpoint_auth_methods_supported", "none"),
        ("token_endpoint_auth_methods_supported", "private_key_jwt"),
        ("token_endpoint_auth_signing_alg_values_supported", "ES256"),
        ("scopes_supported", "atproto"),
        ("dpop_signing_alg_values_supported", "ES256"),
    )
    for field, expected in requirements:
        values = obj.get(field)
        if not isinstance(values, list) or expected not in values:
            raise ValueError(f"Authorization server metadata {field} must include {expected}")

    required_true_fields = (
        "authorization_response_iss_parameter_supported",
        "require_pushed_authorization_requests",
        "client_id_metadata_document_supported",
    )
    for field in required_true_fields:
        if obj.get(field) is not True:
            raise ValueError(f"Authorization server metadata {field} must be true")


# ---------------------------------------------------------------------------
# Key generation
# ---------------------------------------------------------------------------

def generate_ec_keypair() -> JsonWebKey:
    """Generate a new ES256 (P-256) key pair as a JWK."""
    key = JsonWebKey.generate_key("EC", "P-256", is_private=True)
    return key


def generate_dpop_keypair() -> JsonWebKey:
    """Generate a DPoP signing key pair."""
    return generate_ec_keypair()


def generate_client_keypair() -> JsonWebKey:
    """Generate a client assertion signing key pair (confidential client)."""
    key = generate_ec_keypair()
    key_dict = json.loads(key.as_json(is_private=True))
    key_dict["kid"] = generate_token(16)
    return JsonWebKey.import_key(key_dict)


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------

def _client_assertion_jwt(
    client_id: str,
    authserver_url: str,
    client_secret_jwk: JsonWebKey,
) -> str:
    """Create a self-signed JWT for confidential client authentication."""
    return authlib_jwt.encode(
        {"alg": "ES256", "kid": client_secret_jwk["kid"]},
        {
            "iss": client_id,
            "sub": client_id,
            "aud": authserver_url,
            "jti": generate_token(),
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
        },
        client_secret_jwk,
    ).decode("utf-8")


def _authserver_dpop_jwt(
    method: str,
    url: str,
    nonce: str,
    dpop_private_jwk: JsonWebKey,
) -> str:
    """Create a DPoP proof JWT for authorization server requests."""
    dpop_pub_jwk = json.loads(dpop_private_jwk.as_json(is_private=False))
    body: Dict[str, Any] = {
        "jti": generate_token(),
        "htm": method,
        "htu": url,
        "iat": int(time.time()),
        "exp": int(time.time()) + 30,
    }
    if nonce:
        body["nonce"] = nonce
    return authlib_jwt.encode(
        {"typ": "dpop+jwt", "alg": "ES256", "jwk": dpop_pub_jwk},
        body,
        dpop_private_jwk,
    ).decode("utf-8")


def _pds_dpop_jwt(
    method: str,
    url: str,
    access_token: str,
    nonce: str,
    dpop_private_jwk: JsonWebKey,
) -> str:
    """Create a DPoP proof JWT for PDS (resource server) requests."""
    dpop_pub_jwk = json.loads(dpop_private_jwk.as_json(is_private=False))
    body: Dict[str, Any] = {
        "iat": int(time.time()),
        "exp": int(time.time()) + 10,
        "jti": generate_token(),
        "htm": method,
        "htu": url,
        "ath": create_s256_code_challenge(access_token),
    }
    if nonce:
        body["nonce"] = nonce
    return authlib_jwt.encode(
        {"typ": "dpop+jwt", "alg": "ES256", "jwk": dpop_pub_jwk},
        body,
        dpop_private_jwk,
    ).decode("utf-8")


# ---------------------------------------------------------------------------
# DPoP nonce error detection
# ---------------------------------------------------------------------------

def _parse_www_authenticate(data: str) -> Tuple[str, dict]:
    scheme, _, params = data.partition(" ")
    items = urllib.request.parse_http_list(params)
    opts = urllib.request.parse_keqv_list(items)
    return scheme, opts


def _is_dpop_nonce_error(resp) -> bool:
    if resp.status_code not in (400, 401):
        return False
    www_auth = resp.headers.get("WWW-Authenticate")
    if www_auth:
        try:
            scheme, params = _parse_www_authenticate(www_auth)
            if scheme.lower() == "dpop" and params.get("error") == "use_dpop_nonce":
                return True
        except Exception:
            pass
    try:
        body = resp.json()
        if isinstance(body, dict) and body.get("error") == "use_dpop_nonce":
            return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Localhost detection
# ---------------------------------------------------------------------------

def _is_localhost_client(client_id: str) -> bool:
    """Check if client_id is for localhost development."""
    parsed = urlparse(client_id)
    return parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")


def _localhost_redirect_uri(redirect_uri: str) -> str:
    """Convert a localhost redirect_uri to use 127.0.0.1 (required by RFC 8252)."""
    return redirect_uri.replace("://localhost", "://127.0.0.1")


def build_localhost_client_id(redirect_uri: str, scope: str) -> str:
    """Build the special localhost client_id URL per AT Protocol spec.

    Format: ``http://localhost?redirect_uri=<encoded>&scope=<encoded>``
    The redirect_uri in the query param must use 127.0.0.1 per RFC 8252.
    """
    from urllib.parse import urlencode, quote
    loopback_uri = _localhost_redirect_uri(redirect_uri)
    params = urlencode({
        "redirect_uri": loopback_uri,
        "scope": scope,
    }, quote_via=quote)
    return f"http://localhost?{params}"


# ---------------------------------------------------------------------------
# Authorization server HTTP helpers
# ---------------------------------------------------------------------------

def _auth_server_post(
    authserver_url: str,
    client_id: str,
    client_secret_jwk: Optional[JsonWebKey],
    dpop_private_jwk: JsonWebKey,
    dpop_nonce: str,
    post_url: str,
    post_data: dict,
) -> Tuple[str, Any]:
    """POST to the authorization server with DPoP.

    For confidential clients (production), includes a client_assertion JWT.
    For public clients (localhost dev), only sends client_id.
    """
    is_public = _is_localhost_client(client_id) or client_secret_jwk is None

    post_data = {**post_data, "client_id": client_id}
    if not is_public and client_secret_jwk is not None:
        assertion = _client_assertion_jwt(client_id, authserver_url, client_secret_jwk)
        post_data["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        post_data["client_assertion"] = assertion

    dpop_proof = _authserver_dpop_jwt("POST", post_url, dpop_nonce, dpop_private_jwk)
    resp = safe_post(post_url, data=post_data, headers={"DPoP": dpop_proof})

    if _is_dpop_nonce_error(resp):
        dpop_nonce = resp.headers["DPoP-Nonce"]
        logger.debug("Retrying with new auth-server DPoP nonce")
        dpop_proof = _authserver_dpop_jwt("POST", post_url, dpop_nonce, dpop_private_jwk)
        resp = safe_post(post_url, data=post_data, headers={"DPoP": dpop_proof})

    return dpop_nonce, resp


# ---------------------------------------------------------------------------
# OAuth flow: Pushed Authorization Request (PAR) + redirect
# ---------------------------------------------------------------------------

def start_authorization(
    handle: str,
    client_id: str,
    redirect_uri: str,
    scope: str,
    client_secret_jwk: JsonWebKey,
) -> Dict[str, str]:
    """
    Begin the OAuth authorization flow.

    Returns a dict with keys needed to build the redirect URL and to
    complete the flow later (stored server-side in the session).

    Automatically detects localhost development and switches to the
    public-client flow with the special ``http://localhost?...`` client_id.
    """
    # For localhost development, use the AT Protocol localhost client_id format
    # and convert redirect_uri to use 127.0.0.1 (required by RFC 8252)
    if _is_localhost_client(client_id):
        actual_client_id = build_localhost_client_id(redirect_uri, scope)
        actual_redirect_uri = _localhost_redirect_uri(redirect_uri)
        actual_secret_jwk = None  # public client
        logger.info(f"Using localhost OAuth client_id: {actual_client_id}")
        logger.info(f"Using loopback redirect_uri: {actual_redirect_uri}")
    else:
        actual_client_id = client_id
        actual_redirect_uri = redirect_uri
        actual_secret_jwk = client_secret_jwk

    did, pds_url = resolve_identity_to_pds(handle)
    authserver_url = resolve_pds_authserver(pds_url)
    authserver_meta = fetch_authserver_meta(authserver_url)

    dpop_private_jwk = generate_dpop_keypair()
    pkce_verifier = generate_token(48)
    state = generate_token()
    code_challenge = create_s256_code_challenge(pkce_verifier)

    par_body = {
        "response_type": "code",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "state": state,
        "redirect_uri": actual_redirect_uri,
        "scope": scope,
        "login_hint": handle,
    }

    par_url = authserver_meta["pushed_authorization_request_endpoint"]
    dpop_nonce, resp = _auth_server_post(
        authserver_url=authserver_url,
        client_id=actual_client_id,
        client_secret_jwk=actual_secret_jwk,
        dpop_private_jwk=dpop_private_jwk,
        dpop_nonce="",
        post_url=par_url,
        post_data=par_body,
    )

    if resp.status_code != 201 and resp.status_code != 200:
        try:
            error_body = resp.json()
        except Exception:
            error_body = resp.text
        logger.error(f"PAR request failed ({resp.status_code}): {error_body}")
        resp.raise_for_status()

    par_resp = resp.json()

    from urllib.parse import quote
    auth_endpoint = authserver_meta["authorization_endpoint"]
    redirect_url = (
        f"{auth_endpoint}"
        f"?client_id={quote(actual_client_id, safe='')}"
        f"&request_uri={quote(par_resp['request_uri'], safe='')}"
    )

    return {
        "redirect_url": redirect_url,
        "state": state,
        "did": did,
        "pds_url": pds_url,
        "authserver_url": authserver_url,
        "actual_client_id": actual_client_id,
        "actual_redirect_uri": actual_redirect_uri,
        "pkce_verifier": pkce_verifier,
        "dpop_private_jwk": dpop_private_jwk.as_json(is_private=True),
        "dpop_authserver_nonce": dpop_nonce,
    }


# ---------------------------------------------------------------------------
# OAuth flow: token exchange (callback)
# ---------------------------------------------------------------------------

def exchange_code_for_tokens(
    auth_request: dict,
    code: str,
    client_id: str,
    redirect_uri: str,
    client_secret_jwk: Optional[JsonWebKey] = None,
) -> Tuple[dict, str]:
    """
    Exchange the authorization code for access + refresh tokens.

    Returns (token_body, dpop_authserver_nonce).
    """
    authserver_url = auth_request["authserver_url"]
    authserver_meta = fetch_authserver_meta(authserver_url)

    dpop_private_jwk = JsonWebKey.import_key(
        json.loads(auth_request["dpop_private_jwk"])
    )

    # Use public client (no assertion) for localhost
    secret_jwk = None if _is_localhost_client(client_id) else client_secret_jwk

    token_url = authserver_meta["token_endpoint"]
    dpop_nonce, resp = _auth_server_post(
        authserver_url=authserver_url,
        client_id=client_id,
        client_secret_jwk=secret_jwk,
        dpop_private_jwk=dpop_private_jwk,
        dpop_nonce=auth_request["dpop_authserver_nonce"],
        post_url=token_url,
        post_data={
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": auth_request["pkce_verifier"],
        },
    )
    if resp.status_code not in (200, 201):
        try:
            error_body = resp.json()
        except Exception:
            error_body = resp.text
        logger.error(f"Token exchange failed ({resp.status_code}): {error_body}")
    resp.raise_for_status()

    token_body = resp.json()

    # The AT Protocol spec requires verifying that the `sub` in the token
    # response matches the DID we resolved during the authorization request.
    expected_did = auth_request.get("did")
    actual_sub = token_body.get("sub")
    if expected_did and actual_sub and actual_sub != expected_did:
        raise ValueError(
            f"Token sub mismatch: expected {expected_did}, got {actual_sub}. "
            "Possible token substitution attack."
        )

    return token_body, dpop_nonce


# ---------------------------------------------------------------------------
# Token refresh
# ---------------------------------------------------------------------------

class OAuthRefreshError(Exception):
    """Base class for refresh-token failures."""


class OAuthRefreshPermanentError(OAuthRefreshError):
    """The auth server rejected the refresh token (e.g. invalid_grant).

    The stored OAuth session is no longer usable; the user must re-authenticate.
    """


class OAuthRefreshTransientError(OAuthRefreshError):
    """A transient failure (5xx, network, etc). The next attempt may succeed."""


def refresh_tokens(
    oauth_session: dict,
    client_id: str,
    client_secret_jwk: JsonWebKey,
) -> Tuple[dict, str]:
    """
    Refresh an expired access token using the stored refresh token.

    Returns (token_body, dpop_authserver_nonce).

    Raises ``OAuthRefreshPermanentError`` when the auth server rejects the
    refresh token (invalid_grant / invalid_request / unauthorized_client),
    or ``OAuthRefreshTransientError`` for other failures (5xx, network).
    """
    authserver_url = oauth_session["authserver_url"]
    authserver_meta = fetch_authserver_meta(authserver_url)

    dpop_private_jwk = JsonWebKey.import_key(
        json.loads(oauth_session["dpop_private_jwk"])
    )

    token_url = authserver_meta["token_endpoint"]
    dpop_nonce, resp = _auth_server_post(
        authserver_url=authserver_url,
        client_id=client_id,
        client_secret_jwk=client_secret_jwk,
        dpop_private_jwk=dpop_private_jwk,
        dpop_nonce=oauth_session.get("dpop_authserver_nonce", ""),
        post_url=token_url,
        post_data={
            "grant_type": "refresh_token",
            "refresh_token": oauth_session["refresh_token"],
        },
    )

    if resp.status_code in (200, 201):
        return resp.json(), dpop_nonce

    logger.error(f"Token refresh error: {resp.status_code} {resp.text}")

    permanent_oauth_errors = {
        "invalid_grant",
        "invalid_client",
        "unauthorized_client",
        "unsupported_grant_type",
    }

    err = None
    try:
        err = (resp.json() or {}).get("error")
    except Exception:
        err = None

    if err in permanent_oauth_errors:
        raise OAuthRefreshPermanentError(
            f"auth server rejected refresh token: {resp.status_code} {err}"
        )

    raise OAuthRefreshTransientError(
        f"auth server returned {resp.status_code}: {resp.text[:200]}"
    )


# ---------------------------------------------------------------------------
# PDS authenticated requests
# ---------------------------------------------------------------------------

def pds_authed_request(
    method: str,
    url: str,
    oauth_session: dict,
    body: Optional[dict] = None,
) -> Tuple[Any, str]:
    """
    Make an authenticated request to the user's PDS.

    Returns (response, updated_dpop_pds_nonce).
    """
    dpop_private_jwk = JsonWebKey.import_key(
        json.loads(oauth_session["dpop_private_jwk"])
    )
    dpop_pds_nonce = oauth_session.get("dpop_pds_nonce", "")
    access_token = oauth_session["access_token"]

    for _attempt in range(2):
        dpop_jwt = _pds_dpop_jwt(method, url, access_token, dpop_pds_nonce, dpop_private_jwk)
        headers = {
            "Authorization": f"DPoP {access_token}",
            "DPoP": dpop_jwt,
        }

        if method.upper() == "GET":
            resp = safe_get(url, headers=headers)
        else:
            resp = safe_post(url, headers=headers, json=body)

        if _is_dpop_nonce_error(resp):
            dpop_pds_nonce = resp.headers["DPoP-Nonce"]
            logger.debug("Retrying with new PDS DPoP nonce")
            continue
        break

    return resp, dpop_pds_nonce


# ---------------------------------------------------------------------------
# Token revocation
# ---------------------------------------------------------------------------

def revoke_oauth_tokens(
    oauth_session: dict,
    client_id: str,
    client_secret_jwk: Optional[JsonWebKey] = None,
) -> None:
    """Revoke access and refresh tokens at the authorization server.

    Best-effort: logs warnings but does not raise on failure.
    """
    authserver_url = oauth_session.get("authserver_url")
    if not authserver_url:
        return

    try:
        authserver_meta = fetch_authserver_meta(authserver_url)
    except Exception as e:
        logger.warning(f"Could not fetch authserver metadata for revocation: {e}")
        return

    revoke_url = authserver_meta.get("revocation_endpoint")
    if not revoke_url:
        logger.debug("Authorization server has no revocation_endpoint; skipping")
        return

    dpop_private_jwk = JsonWebKey.import_key(
        json.loads(oauth_session["dpop_private_jwk"])
    )
    secret_jwk = None if _is_localhost_client(client_id) else client_secret_jwk
    dpop_nonce = oauth_session.get("dpop_authserver_nonce", "")

    for token_type in ("access_token", "refresh_token"):
        token_value = oauth_session.get(token_type)
        if not token_value:
            continue
        try:
            dpop_nonce, resp = _auth_server_post(
                authserver_url=authserver_url,
                client_id=client_id,
                client_secret_jwk=secret_jwk,
                dpop_private_jwk=dpop_private_jwk,
                dpop_nonce=dpop_nonce,
                post_url=revoke_url,
                post_data={
                    "token": token_value,
                    "token_type_hint": token_type,
                },
            )
            if resp.status_code in (200, 201):
                logger.info(f"Revoked {token_type} at {authserver_url}")
            else:
                logger.warning(f"Revocation of {token_type} returned {resp.status_code}")
        except Exception as e:
            logger.warning(f"Failed to revoke {token_type}: {e}")


# ---------------------------------------------------------------------------
# Client metadata document builder
# ---------------------------------------------------------------------------

def build_client_metadata(
    client_id: str,
    redirect_uri: str,
    client_name: str,
    client_secret_jwk: JsonWebKey,
    scope: str = DEFAULT_SCOPE,
) -> dict:
    """Build the OAuth client metadata document served at the client_id URL."""
    pub_jwk = json.loads(client_secret_jwk.as_json(is_private=False))
    pub_jwk["kid"] = client_secret_jwk["kid"]

    return {
        "client_id": client_id,
        "client_name": client_name,
        "client_uri": client_id.rsplit("/api/", 1)[0] if "/api/" in client_id else client_id,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "private_key_jwt",
        "token_endpoint_auth_signing_alg": "ES256",
        "scope": scope,
        "dpop_bound_access_tokens": True,
        "application_type": "web",
        "jwks": {"keys": [pub_jwk]},
    }
