"""Download a pinned public CA from a vendor archive only after explicit consent."""
from __future__ import annotations

import hashlib
import io
import re
import tarfile
import time
from pathlib import PurePosixPath
from shutil import disk_usage
from tempfile import TemporaryFile
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .ca_store import _check_cancelled, certificate

BASE = "https://cdn-universe-slicer.anycubic.com/prod/"
INDEX = BASE + "dists/noble/main/binary-amd64/Packages"
MAX_PACKAGE = 250 * 1024 * 1024
MAX_EXPANDED = 768 * 1024 * 1024
MAX_MEMBER = 192 * 1024 * 1024
CERT = re.compile(rb"-----BEGIN[ ]CERTIFICATE-----[A-Za-z0-9+/=\s\\nrt-]{64,20000}?-----END CERTIFICATE-----")


def checked_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.hostname != "cdn-universe-slicer.anycubic.com"
            or parts.port not in (None, 443) or parts.username is not None
            or parts.query or parts.fragment or ".." in PurePosixPath(parts.path).parts
            or not re.fullmatch(r"/prod/[a-zA-Z0-9._+/-]+", parts.path)):
        raise ValueError("Unapproved download URL")
    return url


class VendorRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, checked_url(newurl))


def remote(url):
    request = Request(checked_url(url), headers={"User-Agent": "AnyPrintHub-CertificateDownload/2"})
    return build_opener(VendorRedirect()).open(request, timeout=20)


def package_info():
    with remote(INDEX) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError("Index too large")
    for stanza in raw.decode("utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line and not line.startswith(" "))
        if fields.get("Package") != "anycubicslicernext" or fields.get("Architecture") != "amd64":
            continue
        name = fields.get("Filename", "")
        if not re.fullmatch(r"pool/[a-zA-Z0-9._+/-]+\.deb", name) or ".." in PurePosixPath(name).parts or "\\" in name:
            raise ValueError("Unsafe package path")
        size = int(fields.get("Size", "0"))
        digest = fields.get("SHA256", "")
        if not 0 < size <= MAX_PACKAGE or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid package metadata")
        return {"url": checked_url(urljoin(BASE, name)), "size": size, "sha256": digest}
    raise ValueError("Slicer package missing from vendor index")


def download(info, output, *, cancel=None, progress=None):
    digest, count, started = hashlib.sha256(), 0, time.monotonic()
    last_progress = -1
    with remote(info["url"]) as response:
        # read1 returns available data after one transport read, so cancellation
        # and the overall deadline are also checked on slow/dribbling servers.
        reader = getattr(response, "read1", response.read)
        while chunk := reader(64 * 1024):
            _check_cancelled(cancel)
            count += len(chunk)
            if count > info["size"] or time.monotonic() - started > 240:
                raise ValueError("Package download limit exceeded")
            digest.update(chunk)
            output.write(chunk)
            percent = int(100 * count / info["size"])
            if progress is not None and percent != last_progress:
                progress(0.1 + 0.75 * count / info["size"])
                last_progress = percent
    if count != info["size"] or digest.hexdigest() != info["sha256"]:
        raise ValueError("Package integrity mismatch")


class Section(io.RawIOBase):
    def __init__(self, source, size):
        self.source, self.remaining = source, size

    def readable(self):
        return True

    def readinto(self, buffer):
        chunk = self.source.read(min(len(buffer), self.remaining))
        buffer[:len(chunk)] = chunk
        self.remaining -= len(chunk)
        return len(chunk)


def ca_from_deb(source, *, cancel=None):
    expanded, members = 0, 0
    if source.read(8) != b"!<arch>\n":
        raise ValueError("Not a Debian archive")
    while header := source.read(60):
        _check_cancelled(cancel)
        if len(header) != 60 or header[58:60] != b"`\n":
            raise ValueError("Malformed ar header")
        name, size = header[:16].decode("ascii").strip().rstrip("/"), int(header[48:58])
        if size < 0 or size > MAX_PACKAGE:
            raise ValueError("Invalid ar member size")
        if not name.startswith("data.tar"):
            source.seek(size + size % 2, 1)
            continue
        with tarfile.open(fileobj=io.BufferedReader(Section(source, size)), mode="r|*") as archive:
            for item in archive:
                _check_cancelled(cancel)
                members += 1
                expanded += item.size
                if members > 50000 or expanded > MAX_EXPANDED or not 0 <= item.size <= MAX_MEMBER:
                    raise ValueError("Archive expansion limit exceeded")
                if not item.isfile():
                    continue
                filename = PurePosixPath(item.name).name.lower()
                if not (filename.endswith((".crt", ".cer", ".pem", ".so", ".dll")) or ".so." in filename):
                    continue
                content = archive.extractfile(item)
                if content is None:
                    continue
                tail = b""
                while chunk := content.read(1024 * 1024):
                    _check_cancelled(cancel)
                    window = tail + chunk
                    for match in CERT.finditer(window):
                        pem = match.group().replace(b"\\r", b"\r").replace(b"\\n", b"\n")
                        if cert := certificate(pem):
                            return cert
                    tail = window[-32768:]
        raise ValueError("Known Cloud CA not found in vendor package")
    raise ValueError("Debian data archive missing")


def fetch_ca(work, cancel, progress) -> bytes:
    """Inspect a temporary, integrity-checked package without installing it."""
    _check_cancelled(cancel)
    info = package_info()
    _check_cancelled(cancel)
    if disk_usage(work).free < info["size"] + 16 * 1024 * 1024:
        raise OSError("Insufficient space for vendor package")
    with TemporaryFile(dir=work) as package:
        download(info, package, cancel=cancel, progress=progress)
        _check_cancelled(cancel)
        if progress is not None:
            progress(0.9)
        package.seek(0)
        try:
            return ca_from_deb(package, cancel=cancel)
        except (tarfile.TarError, EOFError) as exc:
            raise ValueError("Invalid vendor package") from exc
