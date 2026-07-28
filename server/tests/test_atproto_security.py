import socket
import unittest
from unittest.mock import patch

from server.atproto_security import is_safe_origin, is_safe_url, safe_get


def _dns_result(*addresses):
    results = []
    for address in addresses:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        sockaddr = (address, 443, 0, 0) if family == socket.AF_INET6 else (address, 443)
        results.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
    return results


class SafeUrlTests(unittest.TestCase):
    @patch("server.atproto_security.socket.getaddrinfo")
    def test_accepts_https_host_resolving_to_public_addresses(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("8.8.8.8", "2606:4700:4700::1111")

        self.assertTrue(is_safe_url("https://pds.example.com/oauth/token"))

    @patch("server.atproto_security.socket.getaddrinfo")
    def test_rejects_mixed_public_and_private_dns_results(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("8.8.8.8", "10.0.0.4")

        self.assertFalse(is_safe_url("https://pds.example.com/oauth/token"))

    @patch("server.atproto_security.socket.getaddrinfo")
    def test_rejects_cloud_metadata_address(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("169.254.169.254")

        self.assertFalse(is_safe_url("https://metadata.example.com/latest"))

    @patch("server.atproto_security.socket.getaddrinfo")
    def test_rejects_loopback_ipv6(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("::1")

        self.assertFalse(is_safe_url("https://pds.example.com"))

    @patch("server.atproto_security.socket.getaddrinfo")
    def test_rejects_ipv4_mapped_loopback(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("::ffff:127.0.0.1")

        self.assertFalse(is_safe_url("https://pds.example.com"))

    @patch("server.atproto_security.requests.request")
    @patch("server.atproto_security.socket.getaddrinfo")
    def test_does_not_send_request_to_private_destination(self, getaddrinfo, request):
        getaddrinfo.return_value = _dns_result("10.0.0.4")

        with self.assertRaisesRegex(ValueError, "unsafe URL"):
            safe_get("https://pds.example.com/oauth")

        request.assert_not_called()

    def test_rejects_non_https_credentials_and_fragments(self):
        self.assertFalse(is_safe_url("http://example.com"))
        self.assertFalse(is_safe_url("https://user:pass@example.com"))
        self.assertFalse(is_safe_url("https://example.com/#fragment"))

    @patch("server.atproto_security.socket.getaddrinfo")
    def test_origin_rejects_paths_query_and_fragment(self, getaddrinfo):
        getaddrinfo.return_value = _dns_result("8.8.8.8")

        self.assertTrue(is_safe_origin("https://pds.example.com"))
        self.assertFalse(is_safe_origin("https://pds.example.com/xrpc"))
        self.assertFalse(is_safe_origin("https://pds.example.com?x=1"))
        self.assertFalse(is_safe_origin("https://pds.example.com/#x"))


if __name__ == "__main__":
    unittest.main()
