"""Real local handshakes with synthetic SHA-1 certificates. No HA, broker or account."""

from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest

from custom_components.anyprinthub.tls import mqtt_context


def openssl(*args):
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


class MqttTlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        for ca in ("ca", "other"):
            openssl(
                "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256", "-days", "2",
                "-subj", f"/CN=Synthetic {ca}",
                "-keyout", cls.root / f"{ca}.key", "-out", cls.root / f"{ca}.pem",
            )
        (cls.root / "san.txt").write_text("subjectAltName=DNS:localhost\n")
        for name, ca, days in (
            ("server", "ca", 2), ("client", "ca", 2), ("untrusted", "other", 2), ("expired", "ca", -1),
        ):
            openssl(
                "req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
                "-keyout", cls.root / f"{name}.key", "-out", cls.root / f"{name}.csr",
            )
            openssl(
                "x509", "-req", "-sha1", "-days", days, "-in", cls.root / f"{name}.csr",
                "-CA", cls.root / f"{ca}.pem", "-CAkey", cls.root / f"{ca}.key",
                "-set_serial", "1", "-extfile", cls.root / "san.txt",
                "-out", cls.root / f"{name}.pem",
            )

    def pair(self, name):
        return self.root / f"{name}.pem", self.root / f"{name}.key"

    def context(self):
        return mqtt_context(self.root / "ca.pem", *self.pair("client"))

    def handshake(self, context, server="server", hostname="localhost"):
        """Connect to a broker stand-in that also requires a client certificate."""
        broker = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        broker.set_ciphers("DEFAULT:@SECLEVEL=0")
        broker.load_cert_chain(*self.pair(server))
        broker.load_verify_locations(self.root / "ca.pem")
        broker.verify_mode = ssl.CERT_REQUIRED

        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(5)

            def serve():
                try:
                    conn, _ = listener.accept()
                    with conn, broker.wrap_socket(conn, server_side=True) as secured:
                        secured.sendall(b"verified")
                except OSError:
                    pass  # The client asserts the outcome.

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with socket.create_connection(listener.getsockname(), timeout=5) as conn:
                    with context.wrap_socket(conn, server_hostname=hostname) as secured:
                        return secured.recv(8)
            finally:
                thread.join(6)

    def test_sha1_server_and_client_certificates_connect(self):
        self.assertEqual(self.handshake(self.context()), b"verified")

    def test_sha1_really_needs_level_zero(self):
        for level in (1, 2):
            strict = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            strict.set_ciphers(f"DEFAULT:@SECLEVEL={level}")
            with self.assertRaises(ssl.SSLError):
                strict.load_cert_chain(*self.pair("client"))

    def test_verification_is_not_relaxed(self):
        for case in (
            {"hostname": "wrong.invalid"}, {"server": "untrusted"}, {"server": "expired"},
        ):
            with self.subTest(case), self.assertRaises(ssl.SSLCertVerificationError):
                self.handshake(self.context(), **case)

    def test_context_policy(self):
        context = self.context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(context.cert_store_stats()["x509_ca"], 1)
        for cipher in context.get_ciphers():
            self.assertGreaterEqual(cipher["strength_bits"], 128)
            self.assertNotIn(cipher["auth"], ("auth-null", "auth-psk", "auth-srp"))

    def test_relaxation_does_not_leak_into_other_contexts(self):
        self.context()
        with self.assertRaises(ssl.SSLError):
            ssl.create_default_context().load_cert_chain(*self.pair("client"))

    def test_missing_files_fail_closed(self):
        missing = self.root / "missing.pem"
        with self.assertRaises(FileNotFoundError):
            mqtt_context(missing, *self.pair("client"))
        with self.assertRaises(FileNotFoundError):
            mqtt_context(self.root / "ca.pem", missing, self.root / "client.key")
