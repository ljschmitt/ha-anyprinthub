"""CA bootstrap tests with synthetic certificates and local TLS sockets; no vendor requests."""
from __future__ import annotations

import hashlib
import socket
import ssl
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from custom_components.anyprinthub import ca_store as store


class CertificateStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic bootstrap CA")])
        now = datetime.now(UTC)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1))
                .not_valid_after(now+timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
                .sign(key, hashes.SHA256()))
        cls.cert, cls.key = cert, key
        cls.pem = cert.public_bytes(serialization.Encoding.PEM)
        cls.pin = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.patch = patch.object(store, "CA_PIN", self.pin)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def prepare(self, **kwargs):
        with patch.object(store, "_handshake", side_effect=[self.pem, None]) as handshake:
            result = store.ensure_cache(self.cache, consent=True, **kwargs)
            self.assertEqual([c.args for c in handshake.call_args_list], [(), (self.pem,)])
            return result

    def test_explicit_yes_is_required_even_when_a_cache_exists(self):
        for cached in (False, True):
            if cached:
                self.prepare()
            for value in (False, None, 1, "yes"):
                with self.subTest(value=value), patch.object(store, "_handshake") as handshake:
                    with self.assertRaises(PermissionError):
                        store.ensure_cache(self.cache, consent=value)
                    handshake.assert_not_called()

    def test_only_verified_ca_is_stored_and_reused_offline(self):
        self.assertEqual(self.prepare()["source"], "mqtt_broker")
        self.assertEqual(store.valid_cache(self.cache / store.CACHE_FILENAME), self.pem)
        self.assertEqual([p.name for p in self.cache.iterdir()], [store.CACHE_FILENAME])
        with patch.object(store, "_handshake", side_effect=AssertionError("No request")):
            self.assertEqual(store.ensure_cache(self.cache, consent=True)["network_requests"], 0)

    def test_corruption_requires_renewed_permission(self):
        self.prepare()
        path = self.cache / store.CACHE_FILENAME
        path.write_text("damaged")
        with self.assertRaises(ValueError):
            store.valid_cache(path)
        with self.assertRaises(PermissionError):
            store.ensure_cache(self.cache)
        self.prepare()
        self.assertEqual(store.valid_cache(path), self.pem)

    def test_only_a_single_pre_pinned_issuer_is_accepted(self):
        der = self.cert.public_bytes(serialization.Encoding.DER)
        self.assertEqual(store._pinned_ca([b"leaf", der]), self.pem)
        for chain in ([], [der], [der, b"wrong"], [b"leaf", der, der],
                      [b"leaf", der[:-1]+bytes([der[-1]^1])], [b"x"]*10+[der]):
            with self.assertRaises(ValueError):
                store._pinned_ca(chain)

    def test_second_handshake_failure_never_commits_or_overwrites(self):
        for cached in (False, True):
            path = self.cache / store.CACHE_FILENAME
            if cached:
                path.write_bytes(b"damaged")
            with (
                patch.object(store, "_handshake", side_effect=[self.pem, ssl.SSLError("hostname")]),
                self.assertRaises(ssl.SSLError),
            ):
                store.ensure_cache(self.cache, consent=True)
            self.assertEqual(path.read_bytes() if path.exists() else None, b"damaged" if cached else None)

    def test_no_retry_with_unknown_ca_or_network_failure(self):
        for outcome in (b"foreign", None, OSError("timeout")):
            with patch.object(store, "_handshake", side_effect=[outcome]) as handshake:
                with self.assertRaises((ValueError, OSError)):
                    store.ensure_cache(self.cache, consent=True)
                handshake.assert_called_once_with()
            self.assertEqual(list(self.cache.iterdir()), [])

    def test_cancellation_prevents_cache_and_further_connections(self):
        for step in (0, 0.5):
            event = Event()
            if step == 0:
                event.set()
            with patch.object(store, "_handshake", return_value=self.pem) as handshake:
                with self.assertRaises(InterruptedError):
                    store.ensure_cache(self.cache, consent=True, cancel=event,
                                       progress=lambda value, event=event, step=step: event.set() if value >= step else None)
                self.assertEqual(handshake.call_count, int(step > 0))
            self.assertFalse((self.cache / store.CACHE_FILENAME).exists())

    def server_context(self):
        now = datetime.now(UTC)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
                .issuer_name(self.cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
                .sign(self.key, hashes.SHA256()))
        certfile, keyfile = self.root / "chain.pem", self.root / "key.pem"
        certfile.write_bytes(leaf.public_bytes(serialization.Encoding.PEM)+self.pem)
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.num_tickets = 0  # Avoid TLS 1.3 tickets racing a probe that closes without application data.
        ctx.load_cert_chain(certfile, keyfile)
        return ctx

    @unittest.skipUnless(hasattr(ssl.SSLSocket, "get_unverified_chain"), "Requires Python 3.13+")
    def test_loopback_discovery_and_verified_reconnect_no_mqtt_payload(self):
        ctx = self.server_context()
        results = []
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            listener.settimeout(4)

            def server():
                for _ in range(2):
                    sock, _addr = listener.accept()
                    sock.settimeout(4)
                    try:
                        with sock, ctx.wrap_socket(sock, server_side=True) as conn:
                            results.append(conn.recv(1))
                    except (ssl.SSLError, ConnectionResetError):
                        results.append("rejected")

            thread = Thread(target=server, daemon=True)
            thread.start()
            with patch.object(store, "MQTT_PORT", listener.getsockname()[1]), patch.object(store, "MQTT_HOST", "localhost"):
                store.ensure_cache(self.cache, consent=True)
            thread.join(5)
            self.assertEqual(results, ["rejected", b""])
            self.assertEqual(store.valid_cache(self.cache / store.CACHE_FILENAME), self.pem)

    def test_paho_tls_subscription_and_report_over_loopback(self):
        from custom_components.anyprinthub.mqtt import Broker

        def packet(stream):
            kind = stream.read(1)
            size = 0
            for shift in range(0, 28, 7):
                length = stream.read(1)[0]
                size |= (length & 127) << shift
                if length < 128:
                    return kind, stream.read(size)
            raise AssertionError("Invalid MQTT packet")

        ctx = self.server_context()
        received = Event()
        events = []

        def observe(*args):
            events.append(args)
            if args[0] == "report":
                received.set()

        broker = Broker({"1": {"machine_type": 20030, "key": "fixture"}}, "test", "synthetic", self.pem, observe)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(8)
            with patch.object(store, "MQTT_PORT", listener.getsockname()[1]), patch.object(store, "MQTT_HOST", "localhost"):
                broker.start()
                try:
                    sock, _ = listener.accept()
                    sock.settimeout(5)
                    with sock, ctx.wrap_socket(sock, server_side=True) as conn, conn.makefile("rb") as stream:
                        self.assertIsNone(conn.getpeercert())
                        self.assertEqual(packet(stream)[0], b"\x10")
                        conn.sendall(b"\x20\x02\x00\x00")
                        kind, subscriptions = packet(stream)
                        self.assertEqual(kind, b"\x82")
                        self.assertIn(b"printer/app/20030/fixture/#", subscriptions)
                        self.assertFalse(broker.session.ready)
                        conn.sendall(b"\x90\x04" + subscriptions[:2] + b"\x00\x00")
                        topic = b"anycubic/anycubicCloud/v1/printer/app/20030/fixture/report"
                        body = len(topic).to_bytes(2, "big") + topic + b'{"action":"onlineReport","state":"online"}'
                        conn.sendall(bytes([0x30, len(body)]) + body)
                        self.assertTrue(received.wait(4))
                        self.assertEqual([e[0] for e in events], ["connecting", "subscribing", "ready", "report"])
                        self.assertEqual(events[-1][2]["printer_online"].value, "on")
                        broker.stop()
                        self.assertEqual(packet(stream)[0], b"\xe0")
                finally:
                    broker.stop()
                    broker.join()
        self.assertFalse(broker._thread.is_alive())
