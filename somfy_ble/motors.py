"""MotorEntry register: a JSON list of installed motors with their label QR data.

A motor register entry is a JSON object with at least a "location" field and
either a "qr" field containing the motor's QR code data, or the "eui48" and
"pin" fields directly.

    [{"location": "Bed 3", "qr": "Z:...$I:...$D:202%B:4CC20630C2D1$P:615680%M:1220$F:0036", ...}]

The QR payload carries the BLE MAC (EUI48) and PIN.

Without a QR, give them directly with "eui48" (BLE MAC) or "eui64" (Zigbee address)
plus "pin"; these fields override the QR when both are present.

This data allows a motor to be picked from a menu instead of typing both.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Optional

from . import protocol as P

ENV_VAR = "SOMFY_BLE_MOTORS"
DEFAULT_FILES = ("motors.json", os.path.join("motors", "motors.json"))

QR_RE = re.compile(
    r"^Z:(?P<eui64>[^$]+)\$I:(?P<inst>[^$]+)\$D:(?P<dev>[^%]+)"
    r"%B:(?P<eui48>[^$]+)\$P:(?P<pin>\d+)%M:\d+\$F:(?P<fam>\d+)$"
)


def parse_qr(payload: str) -> dict[str, str]:
    """Motor label QR text -> {eui64, inst, dev, eui48, pin, fam}; {} if unrecognised."""
    m = QR_RE.match((payload or "").strip())
    return m.groupdict() if m else {}


@dataclass
class MotorEntry:
    location: str
    motor: str = ""
    mac: Optional[str] = None   # BLE MAC, from the QR EUI48
    pin: Optional[str] = None

    @property
    def usable(self) -> bool:
        return bool(self.mac and self.pin)


def _read(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list of motors")
    return data


def _entry(item: dict) -> MotorEntry:
    qr = parse_qr(str(item.get("qr") or ""))
    pin = str(item.get("pin") or "").strip() or qr.get("pin")
    return MotorEntry(
        location=str(item.get("location") or "(unnamed)"),
        motor=str(item.get("motor") or ""),
        mac=_mac(item.get("eui48"), item.get("eui64")) or _mac(qr.get("eui48"), qr.get("eui64")),
        pin=pin if pin and pin.isdigit() else None,
    )


def load_motors(path: str) -> list[MotorEntry]:
    return [_entry(item) for item in _read(path) if isinstance(item, dict)]


def find_by_mac(motors: list[MotorEntry], mac: str) -> Optional[MotorEntry]:
    return next((m for m in motors if m.mac == mac), None)


def save_motor(path: str, location: str, mac: str, pin: str) -> bool:
    """Add a motor to the register (creating the file if needed), or update the
    location and PIN of the entry with the same MAC. Other fields are kept.
    Returns True if an existing entry was updated."""
    data = _read(path) if os.path.exists(path) else []
    for item in data:
        if isinstance(item, dict) and _entry(item).mac == mac:
            item["location"] = location
            if _entry(item).pin != pin:
                item["pin"] = pin
            updated = True
            break
    else:
        data.append({"location": location, "eui48": mac, "pin": pin})
        updated = False
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    return updated


def _mac(eui48: object, eui64: object) -> Optional[str]:
    if eui48 and (mac := P.normalize_mac(str(eui48))):
        return mac
    if eui64:
        return P.mac_from_eui64_text(str(eui64))
    return None


def save_path(explicit: Optional[str] = None) -> str:
    """Where 'save' writes: the given/discovered register, else motors.json here."""
    return explicit or default_path() or DEFAULT_FILES[0]


def default_path() -> Optional[str]:
    """$SOMFY_BLE_MOTORS, else motors.json or motors/motors.json in the current directory."""
    env = os.environ.get(ENV_VAR)
    if env:
        return env
    for p in DEFAULT_FILES:
        if os.path.isfile(p):
            return p
    return None


def find(motors: list[MotorEntry], key: str) -> Optional[MotorEntry]:
    """Look up a motor by menu number (1-based) or location (case-insensitive,
    exact match first, then a unique prefix)."""
    key = key.strip()
    if key.isdigit():
        n = int(key)
        return motors[n - 1] if 1 <= n <= len(motors) else None
    low = key.lower()
    exact = [b for b in motors if b.location.lower() == low]
    if exact:
        return exact[0]
    prefix = [b for b in motors if b.location.lower().startswith(low)]
    return prefix[0] if len(prefix) == 1 else None
