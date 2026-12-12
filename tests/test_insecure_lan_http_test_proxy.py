import contextlib
import io
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import insecure_lan_http_test_proxy as insecure_proxy  # noqa: E402


class InsecureLanTestProxyTests(unittest.TestCase):
    def test_listen_host_is_limited_to_private_lan(self):
        self.assertEqual(insecure_proxy._private_listen_host("192.168.1.20"), "192.168.1.20")
        self.assertEqual(insecure_proxy._private_listen_host("10.0.0.5"), "10.0.0.5")
        for invalid in ("0.0.0.0", "::", "127.0.0.1", "8.8.8.8", "localhost", "192.168.1.999"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                insecure_proxy._private_listen_host(invalid)

    def test_target_is_limited_to_unauthenticated_loopback_http(self):
        self.assertEqual(insecure_proxy._loopback_url("http://127.0.0.1:8765/"), "http://127.0.0.1:8765")
        self.assertEqual(insecure_proxy._loopback_url("http://localhost:8765"), "http://localhost:8765")
        for invalid in (
            "https://127.0.0.1:8765",
            "http://192.168.1.5:8765",
            "http://example.com",
            "http://user:secret@127.0.0.1:8765",
            "http://127.0.0.1:8765?token=secret",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                insecure_proxy._loopback_url(invalid)

    def test_cli_requires_explicit_insecure_testing_acknowledgement(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            insecure_proxy.main(["--listen-host", "192.168.1.20"])
        self.assertIn("--i-understand-insecure-testing", stderr.getvalue())

    def test_factory_rechecks_transport_restrictions(self):
        with self.assertRaises(ValueError):
            insecure_proxy.make_insecure_test_server("0.0.0.0", 8766, "http://127.0.0.1:8765")
        with self.assertRaises(ValueError):
            insecure_proxy.make_insecure_test_server("192.168.1.20", 8766, "http://192.168.1.5:8765")


if __name__ == "__main__":
    unittest.main()
