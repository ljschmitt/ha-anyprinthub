"""Prepare the pinned public CA from the selected source after consent."""
from __future__ import annotations

import hashlib
import os
import socket
import ssl
import tempfile
from pathlib import Path
from threading import Lock

MQTT_HOST = "mqtt-universe.anycubic.com"
MQTT_PORT = 8883
MQTT_CONNECT_TIMEOUT = 10

CA_PIN = "5ead4d4d97a7b92a139064cd54dc9d91f310369455d56f70bf6234fe39b3f398"
CACHE_FILENAME = "cloud-ca.pem"
CONSENT_VERSION = 2
_DOWNLOAD_LOCK = Lock()


def tls_rejected(error: ssl.SSLError) -> bool:
    """The peer's handshake alert is distinct from a local certificate failure."""
    return getattr(error, "reason", None) in {
        "SSLV3_ALERT_HANDSHAKE_FAILURE", "TLSV1_ALERT_INSUFFICIENT_SECURITY",
    }


def mqtt_tls_context() -> ssl.SSLContext:
    """Start with no system roots. Only the pinned CA may be added.

    The vendor broker certificate is SHA-1-signed, which OpenSSL rejects from
    security level 1. Lower the level for this broker only, never for HTTPS.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.set_ciphers("DEFAULT:!aNULL:!eNULL:!PSK:!SRP:@SECLEVEL=0")
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    return ctx


def certificate(pem: bytes) -> bytes | None:
    try:
        der = ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
    except (ValueError, UnicodeError):
        return None
    if hashlib.sha256(der).hexdigest() != CA_PIN:
        return None
    return ssl.DER_cert_to_PEM_cert(der).encode("ascii")


def valid_cache(path: Path) -> bytes | None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Invalid certificate cache path")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 32768:
        raise ValueError("Invalid certificate cache file")
    cert = certificate(path.read_bytes())
    if cert is None:
        raise ValueError("Cache fingerprint mismatch")
    return cert


def _check_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("Certificate preparation cancelled")


def _pinned_ca(chain: list[bytes]) -> bytes:
    # Never select the leaf, trust the last element by position or learn a pin.
    if not chain or not 2 <= len(chain) <= 10:
        raise ValueError("Missing or unexpected broker certificate chain")
    matches = [
        der for der in chain[1:]
        if 0 < len(der) <= 8192 and hashlib.sha256(der).hexdigest() == CA_PIN
    ]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous pinned CA")
    return ssl.DER_cert_to_PEM_cert(matches[0]).encode("ascii")


def _handshake(ca: bytes | None = None) -> bytes | None:
    """TLS only. Never send MQTT, user credentials or a client certificate."""
    ctx = mqtt_tls_context()
    if ca is not None:
        ctx.load_verify_locations(cadata=ca.decode("ascii"))
    with (
        socket.create_connection((MQTT_HOST, MQTT_PORT), timeout=MQTT_CONNECT_TIMEOUT) as sock,
        ctx.wrap_socket(sock, server_hostname=MQTT_HOST, do_handshake_on_connect=False) as tls,
    ):
        try:
            tls.do_handshake()
        except ssl.SSLCertVerificationError as exc:
            # The first context deliberately has no roots. Only the expected
            # self-signed root error allows inspection, never a trusted session.
            if ca is not None or exc.verify_code != 19 or not hasattr(tls, "get_unverified_chain"):
                raise
            return _pinned_ca(tls.get_unverified_chain())
        if ca is None:
            raise ValueError("Unexpected trust without pinned CA")
    return None


def verify_cached_broker(directory, cancel=None) -> None:
    """Test TLS before enabling MQTT. A valid cached CA alone proves no connectivity."""
    _check_cancelled(cancel)
    ca = valid_cache(Path(directory) / CACHE_FILENAME)
    if not ca:
        raise ValueError("Missing pinned CA")
    _check_cancelled(cancel)
    _handshake(ca)
    _check_cancelled(cancel)


def _fetch_verified_ca(cancel, progress) -> bytes:
    ca = _handshake()
    if not ca or certificate(ca) != ca:
        raise ValueError("Broker CA fingerprint mismatch")
    if progress is not None:
        progress(0.5)
    _check_cancelled(cancel)
    # A separate, authenticated connection must succeed before persistence.
    _handshake(ca)
    _check_cancelled(cancel)
    return ca


def ensure_cache(directory, *, consent=False, from_package=False, cancel=None, progress=None):
    """Fetch only following a current explicit decision; never called at startup."""
    if consent is not True:
        raise PermissionError("Explicit consent required for certificate preparation")
    while not _DOWNLOAD_LOCK.acquire(timeout=0.1):
        _check_cancelled(cancel)
    try:
        _check_cancelled(cancel)
        directory = Path(directory)
        if directory.is_symlink():
            raise ValueError("Invalid certificate cache directory")
        cache = directory / CACHE_FILENAME
        if cache.is_symlink():
            raise ValueError("Invalid certificate cache file")
        try:
            existing = valid_cache(cache)
        except ValueError:
            existing = None
        if existing:
            return {"source": "cache", "network_requests": 0, "ca_sha256_der": CA_PIN}
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if progress is not None:
            progress(0.05)
        _check_cancelled(cancel)
        with tempfile.TemporaryDirectory(prefix="mqtt-ca-", dir=directory) as work:
            if from_package is True:
                from .ca_package import fetch_ca

                cert = fetch_ca(Path(work), cancel, progress)
                source = "official_slicer_package"
            else:
                cert = _fetch_verified_ca(cancel, progress)
                source = "mqtt_broker"
            _check_cancelled(cancel)
            if not cert or certificate(cert) != cert:
                raise ValueError("Invalid public CA")
            temporary = Path(work) / "verified-ca.pem"
            with temporary.open("xb") as output:
                output.write(cert)
                output.flush()
                os.fsync(output.fileno())
            os.chmod(temporary, 0o600)
            if cache.is_symlink():
                raise ValueError("Invalid certificate cache file")
            _check_cancelled(cancel)
            os.replace(temporary, cache)
        if progress is not None:
            progress(1.0)
        return {"source": source, "network_requests": 2, "ca_sha256_der": CA_PIN}
    finally:
        _DOWNLOAD_LOCK.release()
