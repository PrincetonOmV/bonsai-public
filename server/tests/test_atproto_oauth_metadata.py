import unittest
from unittest.mock import patch

from server.atproto_oauth import _validate_authserver_meta


def _valid_metadata():
    return {
        "issuer": "https://auth.example.com",
        "authorization_endpoint": "https://auth.example.com/oauth/authorize",
        "token_endpoint": "https://auth.example.com/oauth/token",
        "pushed_authorization_request_endpoint": "https://auth.example.com/oauth/par",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
        "token_endpoint_auth_signing_alg_values_supported": ["ES256"],
        "scopes_supported": ["atproto"],
        "authorization_response_iss_parameter_supported": True,
        "require_pushed_authorization_requests": True,
        "dpop_signing_alg_values_supported": ["ES256"],
        "client_id_metadata_document_supported": True,
    }


class AuthorizationServerMetadataTests(unittest.TestCase):
    @patch("server.atproto_oauth.is_safe_url", return_value=True)
    @patch("server.atproto_oauth.is_safe_origin", return_value=True)
    def test_accepts_valid_metadata(self, _is_safe_origin, _is_safe_url):
        _validate_authserver_meta(
            _valid_metadata(),
            "https://auth.example.com",
        )

    @patch("server.atproto_oauth.is_safe_url", return_value=True)
    @patch("server.atproto_oauth.is_safe_origin", return_value=True)
    def test_rejects_issuer_origin_mismatch(self, _is_safe_origin, _is_safe_url):
        metadata = _valid_metadata()
        metadata["issuer"] = "https://attacker.example"

        with self.assertRaisesRegex(ValueError, "issuer does not match"):
            _validate_authserver_meta(metadata, "https://auth.example.com")

    @patch("server.atproto_oauth.is_safe_url")
    @patch("server.atproto_oauth.is_safe_origin", return_value=True)
    def test_rejects_unsafe_token_endpoint(self, _is_safe_origin, is_safe_url):
        is_safe_url.side_effect = lambda url: not url.endswith("/oauth/token")

        with self.assertRaisesRegex(ValueError, "unsafe token_endpoint"):
            _validate_authserver_meta(
                _valid_metadata(),
                "https://auth.example.com",
            )


if __name__ == "__main__":
    unittest.main()
