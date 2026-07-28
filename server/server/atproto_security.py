"""Hardened HTTP helpers for AT Protocol OAuth discovery.

OAuth PDS and authorization-server locations are attacker-controlled network
input. These helpers reject non-public destinations before any request and cap
response bodies to avoid turning discovery into an internal-network or memory
exhaustion primitive.

Application checks cannot fully eliminate DNS rebinding on their own. Production
deployments should also deny egress to loopback, private, link-local, reserved,
and cloud-metadata address ranges at the network layer.
"""

import ipaddress
import socket
from urllib.parse import urlparse

import requests

_BLOCKED_TLDS = {"local", "arpa", "internal", "localhost"}
_MAX_RESPONSE_BYTES = 1024 * 1024


def _normalized_hostname(hostname: str) -> str:
    """Return a lowercase ASCII hostname suitable for DNS resolution."""
    return hostname.rstrip(".").encode("idna").decode("ascii").lower()


def _is_public_ip(address: str) -> bool:
    """Return whether an IPv4/IPv6 address is globally routable."""
    address = address.split("%", 1)[0]  # Strip an IPv6 scope identifier.
    parsed = ipaddress.ip_address(address)
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        parsed = parsed.ipv4_mapped
    return parsed.is_global


def _resolves_only_to_public_ips(hostname: str, port: int) -> bool:
    """Resolve *hostname* and reject it if any result is not public."""
    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(
                hostname,
                port,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
            )
        }
    except (OSError, UnicodeError, ValueError):
        return False

    if not addresses:
        return False

    try:
        return all(_is_public_ip(address) for address in addresses)
    except ValueError:
        return False


def is_safe_url(url: str) -> bool:
    """Return whether *url* is an HTTPS URL resolving only to public IPs."""
    try:
        parts = urlparse(url)
        if parts.scheme != "https" or parts.hostname is None:
            return False
        if parts.username or parts.password or parts.fragment:
            return False

        hostname = _normalized_hostname(parts.hostname)
        if not hostname or hostname == "localhost":
            return False

        segments = hostname.split(".")
        if segments[-1] in _BLOCKED_TLDS:
            return False

        port = parts.port or 443
        return _resolves_only_to_public_ips(hostname, port)
    except (UnicodeError, ValueError):
        return False


def is_safe_origin(url: str) -> bool:
    """Return whether *url* is a safe, simple HTTPS origin URL."""
    try:
        parts = urlparse(url)
        if parts.path not in ("", "/") or parts.params or parts.query or parts.fragment:
            return False
        return is_safe_url(url)
    except ValueError:
        return False


def _safe_request(method: str, url: str, **kwargs) -> requests.Response:
    """Make a bounded HTTP request after validating its destination."""
    if not is_safe_url(url):
        raise ValueError(f"Refusing to fetch potentially unsafe URL: {url}")

    kwargs.setdefault("timeout", (3, 10))
    kwargs["allow_redirects"] = False
    kwargs["stream"] = True
    response = requests.request(method, url, **kwargs)

    chunks = []
    total = 0
    try:
        # Content-Length is advisory; use it only as an early reject. A missing
        # or malformed value falls through to the streaming cap below, which is
        # the authoritative limit.
        declared_length = response.headers.get("Content-Length")
        if declared_length and declared_length.isdigit():
            if int(declared_length) > _MAX_RESPONSE_BYTES:
                raise ValueError("OAuth response exceeded the maximum allowed size")

        for chunk in response.iter_content(chunk_size=64 * 1024):
            total += len(chunk)
            if total > _MAX_RESPONSE_BYTES:
                raise ValueError("OAuth response exceeded the maximum allowed size")
            chunks.append(chunk)
    finally:
        response.close()

    response._content = b"".join(chunks)
    response._content_consumed = True
    return response


def safe_get(url: str, **kwargs) -> requests.Response:
    """``GET`` an HTTPS URL only when it resolves to public addresses."""
    return _safe_request("GET", url, **kwargs)


def safe_post(url: str, **kwargs) -> requests.Response:
    """``POST`` an HTTPS URL only when it resolves to public addresses."""
    return _safe_request("POST", url, **kwargs)
