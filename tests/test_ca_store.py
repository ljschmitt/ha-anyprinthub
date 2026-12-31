"""CA bootstrap tests with synthetic certificates and local TLS sockets; no vendor requests."""
from __future__ import annotations

import hashlib
import io
import socket
import ssl
import tarfile
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from custom_components.anyprinthub import ca_package, ca_store as store


def vendor_archive(pem):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        content = b"x" * (1024 * 1024 - 20) + pem.replace(b"\n", b"\\n") + b"\x00"
        item = tarfile.TarInfo("../../anycubic.so")
        item.size = len(content)
        archive.addfile(item, io.BytesIO(content))
    payload = buffer.getvalue()
    header = b"data.tar.gz/".ljust(48) + str(len(payload)).encode().ljust(10) + b"`\n"
    return b"!<arch>\n" + header + payload


def vendor_index(deb, name="pool/test.deb"):
    return (f"Package: anycubicslicernext\nArchitecture: amd64\nFilename: {name}\n"
            f"Size: {len(deb)}\nSHA256: {hashlib.sha256(deb).hexdigest()}\n").encode()


def sha1_signed(leaf, key):
    """Re-sign a certificate with SHA-1, which cryptography's builder refuses.

    The SHA-1 and SHA-256 RSA identifiers differ only in the final byte and the
    signature is the final field, so all DER lengths stay valid.
    """
    old, new = (bytes.fromhex("06092a864886f70d0101" + end) for end in ("0b", "05"))
    body = leaf.tbs_certificate_bytes.replace(old, new)
    der = leaf.public_bytes(serialization.Encoding.DER).replace(old, new)
    signature = key.sign(body, padding.PKCS1v15(), hashes.SHA1())
    return ssl.DER_cert_to_PEM_cert(der[:-len(signature)] + signature).encode("ascii")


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

    def test_android_client_uses_same_tls_checks_and_separate_login(self):
        import bcrypt
        from custom_components.anyprinthub.mqtt import make_client

        with patch("paho.mqtt.client.Client") as create:
            client = make_client("fixture", "session", self.pem, "android")
            context = client.tls_set_context.call_args.args[0]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            user, proof = client.username_pw_set.call_args.args
            self.assertTrue(user.startswith("user|app|fixture|"))
            self.assertTrue(bcrypt.checkpw(hashlib.md5(b"session").hexdigest().encode(), proof.encode()))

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

    def test_package_consent_pin_and_offline_cache(self):
        deb = vendor_archive(self.pem)
        values = []
        with (
            patch.object(ca_package, "remote", side_effect=[io.BytesIO(vendor_index(deb)), io.BytesIO(deb)]) as remote,
            patch.object(store, "_handshake", side_effect=AssertionError("No MQTT during download")),
        ):
            with self.assertRaises(PermissionError):
                store.ensure_cache(self.cache, from_package=True)
            remote.assert_not_called()
            result = store.ensure_cache(self.cache, consent=True, from_package=True, progress=values.append)
            self.assertEqual(result["source"], "official_slicer_package")
            self.assertEqual(values, sorted(values))
            self.assertEqual(values[-1], 1)
            self.assertEqual(store.valid_cache(self.cache / store.CACHE_FILENAME), self.pem)
            self.assertEqual([p.name for p in self.cache.iterdir()], [store.CACHE_FILENAME])
            self.assertFalse((self.root / "anycubic.so").exists())
            for package in (True, False):
                self.assertEqual(store.ensure_cache(self.cache, consent=True, from_package=package)["source"], "cache")
            self.assertEqual([c.args[0] for c in remote.call_args_list],
                             [ca_package.INDEX, ca_package.BASE + "pool/test.deb"])

    def test_package_failures_do_not_replace_cache_or_use_broker(self):
        self.cache.mkdir()
        path = self.cache / store.CACHE_FILENAME
        path.write_bytes(b"damaged")
        deb = vendor_archive(self.pem)
        missing = vendor_archive(b"no certificate")
        for expected, received, pin in (
            (deb, deb[:-1], self.pin), (deb, b"x" + deb[1:], self.pin),
            (deb, deb + b"x", self.pin), (deb, deb, "0" * 64),
            (missing, missing, self.pin), (b"bad", b"bad", self.pin),
        ):
            with (
                patch.object(store, "CA_PIN", pin),
                patch.object(ca_package, "remote", side_effect=[io.BytesIO(vendor_index(expected)), io.BytesIO(received)]),
                patch.object(store, "_handshake", side_effect=AssertionError("No fallback")),
                self.assertRaises(ValueError),
            ):
                store.ensure_cache(self.cache, consent=True, from_package=True)
            self.assertEqual(path.read_bytes(), b"damaged")
            self.assertEqual(list(self.cache.iterdir()), [path])

    def test_package_cancellation_and_space_limit(self):
        deb = vendor_archive(self.pem)
        cancel = Event()
        with patch.object(ca_package, "remote", side_effect=[io.BytesIO(vendor_index(deb)), io.BytesIO(deb)]):
            with self.assertRaises(InterruptedError):
                store.ensure_cache(self.cache, consent=True, from_package=True, cancel=cancel,
                                   progress=lambda value: cancel.set() if value > 0.1 else None)
        with (
            patch.object(ca_package, "remote", return_value=io.BytesIO(vendor_index(deb))) as remote,
            patch.object(ca_package, "disk_usage") as disk,
        ):
            disk.return_value.free = 0
            with self.assertRaises(OSError):
                store.ensure_cache(self.cache, consent=True, from_package=True)
            remote.assert_called_once_with(ca_package.INDEX)
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_package_source_and_size_limits(self):
        for url in ("http://cdn-universe-slicer.anycubic.com/prod/test", "https://example.org/prod/test",
                    ca_package.BASE + "../test", ca_package.BASE + "%2e%2e/test", ca_package.BASE + "test?q"):
            with self.assertRaises(ValueError):
                ca_package.VendorRedirect().redirect_request(None, None, 302, "", {}, url)
        for name in ("pool/../x.deb", "pool/a.deb?test", "https://example.org/test.deb", "pool/file.exe"):
            with patch.object(ca_package, "remote", return_value=io.BytesIO(vendor_index(b"x", name))):
                with self.assertRaises(ValueError):
                    ca_package.package_info()
        with (
            patch.object(ca_package, "MAX_PACKAGE", 1),
            patch.object(ca_package, "remote", return_value=io.BytesIO(vendor_index(b"xx"))),
            self.assertRaises(ValueError),
        ):
            ca_package.package_info()
        with patch.object(ca_package, "MAX_MEMBER", 128), self.assertRaises(ValueError):
            ca_package.ca_from_deb(io.BytesIO(vendor_archive(self.pem)))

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

    def test_broker_check_preserves_trust_and_requires_pinned_cache(self):
        context = store.mqtt_tls_context()
        self.assertEqual(context.security_level, 0)
        for cipher in context.get_ciphers():
            self.assertGreaterEqual(cipher["strength_bits"], 128)
            self.assertNotIn(cipher["auth"], ("auth-null", "auth-psk", "auth-srp"))
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(context.get_ca_certs(), [])
        self.prepare()
        path = self.cache / store.CACHE_FILENAME
        with patch.object(store, "_handshake", side_effect=ssl.SSLError("rejected")) as handshake:
            with self.assertRaises(ssl.SSLError):
                store.verify_cached_broker(self.cache)
            self.assertEqual(path.read_bytes(), self.pem)
            cancel = Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                store.verify_cached_broker(self.cache, cancel)
            path.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                store.verify_cached_broker(self.cache)
            path.unlink()
            with self.assertRaises(ValueError):
                store.verify_cached_broker(self.cache)
            handshake.assert_called_once_with(self.pem)

    def sha1_server(self, *, trusted=True, expired=False):
        """Mimic the documented vendor leaf: SHA-1, wildcard CN and no DNS SAN."""
        now = datetime.now(UTC)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        # The same issuer name with another key isolates the signature check.
        leaf = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "*.example.test")]))
                .issuer_name(self.cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now-timedelta(days=3)).not_valid_after(now+timedelta(days=-1 if expired else 1))
                .sign(self.key if trusted else key, hashes.SHA256()))
        certfile, keyfile = self.root / "sha1.pem", self.root / "sha1.key"
        certfile.write_bytes(sha1_signed(leaf, self.key if trusted else key))
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
        ctx.load_cert_chain(certfile, keyfile)
        return ctx

    def connect(self, server, client, hostname="mqtt.example.test"):
        client.load_verify_locations(cadata=self.pem.decode("ascii"))
        left, right = socket.socketpair()
        left.settimeout(5)
        right.settimeout(5)

        def serve():
            try:
                with right, server.wrap_socket(right, server_side=True) as conn:
                    conn.sendall(b"verified")
            except OSError:
                pass  # The client asserts the outcome.

        thread = Thread(target=serve, daemon=True)
        thread.start()
        try:
            with left, client.wrap_socket(left, server_hostname=hostname) as conn:
                return conn.recv(8)
        finally:
            left.close()
            thread.join(6)

    def test_sha1_broker_certificate_connects_only_with_mqtt_context(self):
        server = self.sha1_server()
        for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            with self.subTest(version=version):
                context = store.mqtt_tls_context()
                context.maximum_version = version
                context.minimum_version = version
                self.assertEqual(self.connect(server, context), b"verified")
        strict = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        strict.set_ciphers("DEFAULT:@SECLEVEL=1")
        with self.assertRaises(ssl.SSLError):
            self.connect(server, strict)

    def test_sha1_compatibility_keeps_certificate_checks(self):
        for label, options, hostname in (
            ("hostname", {}, "mqtt.other.test"),
            ("untrusted", {"trusted": False}, "mqtt.example.test"),
            ("expired", {"expired": True}, "mqtt.example.test"),
        ):
            with self.subTest(label), self.assertRaises(ssl.SSLCertVerificationError):
                self.connect(self.sha1_server(**options), store.mqtt_tls_context(), hostname)

    def test_cached_tls_probe_checks_hostname_without_mqtt(self):
        self.prepare()
        ctx = self.server_context()
        results = []
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            listener.settimeout(5)

            def server():
                for _ in range(2):
                    sock, _ = listener.accept()
                    sock.settimeout(3)
                    try:
                        with sock, ctx.wrap_socket(sock, server_side=True) as conn:
                            results.append(conn.recv(1))
                    except (ssl.SSLError, ConnectionResetError):
                        results.append("rejected")

            thread = Thread(target=server, daemon=True)
            thread.start()
            with patch.object(store, "MQTT_PORT", listener.getsockname()[1]):
                with patch.object(store, "MQTT_HOST", "localhost"):
                    store.verify_cached_broker(self.cache)
                with patch.object(store, "MQTT_HOST", "127.0.0.1"):
                    with self.assertRaises(ssl.SSLCertVerificationError):
                        store.verify_cached_broker(self.cache)
            thread.join(6)
            self.assertEqual(results, [b"", "rejected"])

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

        broker = Broker({"1": {"machine_type": 20030, "key": "fixture"}}, "test", "synthetic",
                        self.pem, observe, account="42")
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
                        account = b"anycubic/anycubicCloud/v1/server/app/42/" + hashlib.md5(b"42").hexdigest().encode()
                        self.assertIn(account + b"/slice/report", subscriptions)
                        self.assertIn(account + b"/fdmslice/report", subscriptions)
                        conn.sendall(b"\x90\x06" + subscriptions[:2] + b"\x00" * 4)
                        topic = account + b"/fdmslice/report"
                        body = len(topic).to_bytes(2, "big") + topic + b'{"code":200}'
                        conn.sendall(bytes([0x30, len(body)]) + body)
                        topic = b"anycubic/anycubicCloud/v1/printer/app/20030/fixture/report"
                        body = len(topic).to_bytes(2, "big") + topic + b'{"action":"onlineReport","state":"online"}'
                        conn.sendall(bytes([0x30, len(body)]) + body)
                        self.assertTrue(received.wait(4))
                        self.assertEqual([e[0] for e in events],
                                         ["connecting", "subscribing", "ready", "slice_report", "report"])
                        self.assertEqual(events[-1][2]["printer_online"].value, "on")
                        broker.stop()
                        self.assertEqual(packet(stream)[0], b"\xe0")
                finally:
                    broker.stop()
                    broker.join()
        self.assertFalse(broker._thread.is_alive())
