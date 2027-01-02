"""Prepare a private library cache, then run the camera app without privileges."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path("/opt/camera")
CACHE = Path("/data/anyprinthub-sdk")


def verified(directory, expected):
    if directory.is_symlink() or not directory.is_dir():
        return False
    if {entry.name for entry in directory.iterdir()} != set(expected):
        return False
    for name, digest in expected.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                return False
    return True


def main():
    os.umask(0o077)
    if os.getuid() == 0:
        CACHE.mkdir(mode=0o700, exist_ok=True)
        handle = os.open(CACHE, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(handle, 65534, 65534)
        finally:
            os.close(handle)
        os.setgroups([])
        os.setgid(65534)
        os.setuid(65534)
    manifest = (ROOT / "sdk.sha256").read_bytes()
    expected = {name: digest for digest, name in
                (line.split() for line in manifest.decode("ascii").splitlines())}
    directory = CACHE / hashlib.sha256(manifest).hexdigest()
    if not verified(directory, expected):
        print("Downloading verified camera libraries from Agora", flush=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            libraries = Path(tmp) / "libraries"
            subprocess.run(["sh", ROOT / "fetch-sdk.sh", libraries], cwd=tmp, check=True)
            if not verified(libraries, expected):
                raise RuntimeError("Library verification failed")
            if directory.is_symlink() or directory.exists():
                directory.rename(Path(tmp) / "old")
            libraries.rename(directory)
    os.environ["LD_LIBRARY_PATH"] = str(directory)
    os.execv(sys.executable, [sys.executable, "-IB", str(ROOT / "gateway.py"), *sys.argv[1:]])


if __name__ == "__main__":
    main()
