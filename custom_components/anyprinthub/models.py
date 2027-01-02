"""Known product labels and protocol exceptions. Never infer MQTT routes from labels."""

from dataclasses import dataclass
import re

KOBRA_X = "20030"
S1_MAX = "20029"
KOBRA_2_MAX = "20023"
ACE_2_PRO = "40002"
# Label recognition only. Do not infer machine numbers, MQTT routes or write permissions.
OBSERVATION_ONLY = {
    "Kobra 2 Plus": "fdm",
    "Photon M3 Premium": "resin", "Photon Mono M5": "resin", "Photon Mono M5s Pro": "resin",
    "Photon Mono M7": "resin", "Photon Mono M7 Max": "resin",
    "Photon P1": "resin", "Photon P1 Max": "resin",
}
PRODUCTS = {
    **OBSERVATION_ONLY,
    "Kobra 2": "fdm", "Kobra 2 Pro": "fdm", "Kobra 2 Max": "fdm",
    "Kobra 3": "fdm", "Kobra 3 Combo": "fdm", "Kobra 3 Combo V2": "fdm",
    "Kobra 3 Max": "fdm", "Kobra S1": "fdm", "Kobra S1 Max": "fdm",
    "Kobra X": "fdm", "Photon Mono M5s": "resin", "Photon Mono M7 Pro": "resin",
}
# Only mappings established by the reference implementation.
BY_NUMBER = {KOBRA_X: "Kobra X", S1_MAX: "Kobra S1 Max", KOBRA_2_MAX: "Kobra 2 Max"}
LABELS = {label.casefold(): label for label in PRODUCTS}
LABELS.update({"m7 pro": "Photon Mono M7 Pro", "photon m7 pro": "Photon Mono M7 Pro",
               "kobra 3 v2 combo": "Kobra 3 Combo V2", "kobra 3 v2": "Kobra 3 V2"})


def model_number(value):
    if type(value) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,5}", str(value)):
        return str(value)
    return ""


def _label(value):
    if not isinstance(value, str):
        return None
    text = " ".join(value.casefold().replace("-", " ").split()).removeprefix("anycubic ")
    return LABELS.get(text)


def _technology(row):
    base = row.get("base")
    raw = row.get("material_type") or (base.get("material_type") if isinstance(base, dict) else None)
    if isinstance(raw, str):
        return {"filament": "fdm", "fdm": "fdm", "resin": "resin", "lcd": "resin"}.get(raw.strip().lower())
    return None


def _firmware(row):
    raw = row.get("version")
    if isinstance(raw, dict):
        raw = raw.get("firmware_version")
    if isinstance(raw, str) and re.fullmatch(r"[vV]?\d{1,4}(?:\.\d{1,5}){1,5}(?:[-_][\w.]{1,12})?", raw):
        return raw
    return None


@dataclass(frozen=True)
class Model:
    number: str = ""
    label: str | None = None
    technology: str = "unknown"
    firmware: str | None = None
    conflict: bool = False

    @property
    def observation_only(self):
        return self.label in OBSERVATION_ONLY

    @property
    def codec(self):
        """Fallback applies only to decoding. The transport requires a real machine_type."""
        if self.conflict:
            return ""
        if self.label == "Kobra X":
            return KOBRA_X
        if self.label == "Kobra S1 Max":
            return S1_MAX
        return self.number


def identify(row, detail=None, previous=None):
    detail = detail or {}
    code = model_number(row.get("machine_type"))
    extra = model_number(detail.get("machine_type"))
    if code and extra and code != extra:
        return Model(code, conflict=True)
    number = code or extra
    if previous and previous.number != number:
        previous = None
    known = BY_NUMBER.get(number)
    listed, detailed = _label(row.get("model")), _label(detail.get("model"))
    reported = detailed or listed
    label = known or reported or (previous.label if previous else None)
    expected = PRODUCTS.get(label, "fdm" if label == "Kobra 3 V2" else None)
    primary, secondary = _technology(row), _technology(detail)
    material = secondary or primary
    conflict = bool((known and reported and known != reported)
                    or (listed and detailed and PRODUCTS.get(listed, "fdm") != PRODUCTS.get(detailed, "fdm"))
                    or (listed and detailed and listed != detailed
                        and (listed in OBSERVATION_ONLY or detailed in OBSERVATION_ONLY))
                    or (primary and secondary and primary != secondary)
                    or (material and expected and material != expected))
    firmware = _firmware(detail) or _firmware(row) or (previous.firmware if previous else None)
    technology = material or expected or (previous.technology if previous else "unknown")
    return Model(number, label, "unknown" if conflict else technology, firmware, conflict)
