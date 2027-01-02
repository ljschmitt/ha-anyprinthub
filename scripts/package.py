"""Build and verify a local HA installation ZIP without reading deployment settings."""

import argparse
import io
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = Path("custom_components/anyprinthub")
FILES = frozenset({
    "__init__.py", "anyprinthub-card.js", "binary_sensor.py", "button.py", "monitor.py",
    "panel.js", "toolpath.py", "camera_session.py", "camera_relay.py", "viewer.js", "agora-4.24.4.js", "Agora-LICENSE.txt",
    "models.py", "capabilities.py", "ca_package.py", "ca_store.py", "cloud.py",
    "config_flow.py", "connection.py", "diagnostics.py", "frontend.py", "ace.py", "archive.py",
    "gcode.py", "transfer.py", "files.py", "file_manager.py", "rolls.py", "hardware.py", "light.py", "select.py", "history.py", "image.py",
    "materials.py", "maintenance.py", "controls.py", "guide.py", "parts.py", "update.py", "workbench.py", "file_actions.py", "services.py", "services.yaml", "icons.json", "manifest.json", "mqtt.py", "password_login.py", "runtime.py", "sensor.py",
    "snapshot.py", "spools.py", "strings.json", "switch.py", "telemetry.py", "translations/de.json",
    "translations/en.json", "hardware.webp", "kobra-3.webp", "kobra-x.webp",
})
SENSITIVE = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]*PRIVATE KEY|CERTIFICATE)-----"
    rb"|\b(?:AC_KNOWN_(?:AID|SEC)|(?:ANYPRINTHUB_)?(?:app_id|app_secret|client_id))"
    rb"""['"]?\s*[:=]\s*(?:[rubf]{0,2}['"][^'"]|\d)""",
    re.IGNORECASE,
)


def build(directory=ROOT / COMPONENT):
    """Reject unreviewed component files, then check the actual archive contents."""
    for path in (directory, *directory.rglob("*")):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Links are not allowed in the component")
        if path.is_dir() or (path.parent.name == "__pycache__" and path.suffix == ".pyc"):
            continue
        if path.relative_to(directory).as_posix() not in FILES or not path.is_file():
            raise ValueError("Unexpected component file")
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name in sorted(FILES):
            data = (directory / name).read_bytes()
            if SENSITIVE.search(data):
                raise ValueError(f"Possible embedded credentials in {name}")
            archive.writestr((COMPONENT / name).as_posix(), data)
    with ZipFile(output) as archive:
        expected = sorted((COMPONENT / name).as_posix() for name in FILES)
        if sorted(archive.namelist()) != expected or archive.testzip() is not None:
            raise ValueError("Unexpected or corrupt ZIP content")
    return output.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional new ZIP path. Default is verification only.")
    args = parser.parse_args()
    payload = build()
    if args.output:
        with args.output.open("xb") as target:
            target.write(payload)
    print(f"Verified {len(FILES)} installation files.")
