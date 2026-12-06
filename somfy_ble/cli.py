"""Interactive CLI for Somfy Sonesse2 motors over the computer's own Bluetooth.

Same commands as the ESP32 firmware (somfy-ble-cli/somfy-ble-cli.ino).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
from typing import Awaitable, Optional, TypeVar

from bleak.exc import BleakError

from . import __version__
from . import motors as MR
from . import cbor as C
from . import protocol as P
from .ble import (IS_MACOS, BluetoothUnavailable, CharNotFound, Motor, NotConnected, ScanEntry,
                  entry_matches, find_device, scan)

T = TypeVar("T")

PROMPT = "somfy> "

# Human-scale spacing the motor needs between config-file commands
# (same values as the firmware).
CFG_READ_STEP_DELAY = 1.8

# Sonesse2 motors advertise only every few seconds (irregularly), so scans
# need to be longer than you'd expect.
SCAN_SECONDS = 10.0
FIND_SECONDS = 30.0
CFG_WRITE_STEP_DELAY = 0.5
FILESTATUS_POLLS = 5


class CommandError(Exception):
    """A command failed; message is shown as [ERR]."""


# ─── Output ───────────────────────────────────────────────────────

def ok(msg: str) -> None:
    print(f"  [OK] {msg}")


def err(msg: str) -> None:
    print(f"  [ERR] {msg}")


def warn(msg: str) -> None:
    print(f"  [!] {msg}")


def info(msg: str) -> None:
    print(f"  [..] {msg}")


def box(title: str, lines: list[str], width: int = 60) -> None:
    print(f"  ┌─ {title} " + "─" * max(0, width - len(title) - 4))
    for line in lines:
        print(f"  │ {line}")
    print("  └" + "─" * width)


def hexdump(data: bytes) -> list[str]:
    out = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"{off:04X}  {P.hexstr(chunk):<47}  {asc}")
    return out


HELP = """
┌─ Commands ──────────────────────────────────────────────────
│ Confidence: ★★★=tested ★★=RE'd by mrmelair ★=guessed ?=unknown
│
│ SETUP
│   motors [#|name]     List motors from the register / connect to one
│   scan [secs] [all]   Scan for motors, default 10s (all: every device)
│   target <mac|#>      Set target by label MAC, scan #, or address
│   pin <code>          Set PIN code (from motor label)
│   save [location]     Save target + PIN to the motors file
│   connect [target]    Connect to target motor           ★★★
│   disconnect          Disconnect from motor
│   auth                Authenticate with PIN             ★★★
│   status              Show connection status
│
│ DIAGNOSTICS
│   identify            Make motor jog to identify        ★★★
│   services            List BLE services (annotated)
│   info                Read device info & network details
│
│ MOVEMENT
│   up [step]           Move up (1-500, default 100)      ★★★
│   down [step]         Move down (1-500, default 100)    ★★★
│   tilt-up [step]      Jog secondary/tilt up (default 50)  ★
│   tilt-down [step]    Jog secondary/tilt down             ★
│   orient <0-100>      Go to slat orientation            ★★
│   tilt-read           Read slat orientation char        ★★
│   stop                Stop movement                     ★★★
│   goto <pos>          Go to position (0-32767)          ★★
│   open / close        Full open / close (venetian?)     ★★
│
│ CALIBRATION
│   range start|half|full  Begin / save range config      ★★
│   limit up|down       Set end limit at current pos      ★★
│   dir cw|ccw          Set rotation direction            ★★
│
│ CONFIG FILES (CBOR protocol via WriteData)              ★★
│   config list         Show available config files
│   config read <file>  Read & decode config file
│   config dump <file> [out.cbor]  Hex dump (and save) config file
│   config set <file> <key> <value>  Set a field
│     file: motor, radio, type, hmi
│     e.g.: config set motor Application Venetian
│
│ RAW BLE ACCESS
│   read <prefix>       Read characteristic by UUID prefix
│   write <prefix> <hex>  Write raw bytes to UUID prefix
│
│ DANGER ZONE (each needs a yes-... confirmation as the next command)
│   factory-reset       Full factory reset                ★★
│   leave-network       Leave Zigbee network              ★★★
│   delivery-mode       Motor off until button press      ★★
│
│   help / wizard       Show help / calibration guide
│   quit                Exit (also Ctrl-D)
└─────────────────────────────────────────────────────────────
"""

WIZARD = [
    " 1. scan / target / pin / connect / auth",
    " 2. identify          - Verify (motor jogs)",
    " 3. config read motor - Check Application type",
    "    If 'Roller', set to 'Venetian' for tilt:",
    "    config set motor Application Venetian",
    " 4. range start       - Begin calibration",
    " 5. down/up + limits  - Set lift travel",
    " 6. range start       - Start tilt range capture",
    " 7. tilt-down/up      - Jog secondary/tilt travel",
    " 8. range full        - Stop/save full tilt range",
    " 9. config read motor - Verify LiftRange/TiltRange",
    "10. dir cw/ccw        - Fix direction if needed",
    "Then test: orient 0 / orient 100 and Zigbee tilt_1.",
]

CONFIG_LIST = [
    "motor (0x00C4)  Motor settings                   ★★",
    "  Application, LiftRange, ReversedDirection,",
    "  NominalSpeed, Ramps, IntermediatePositions",
    "",
    "radio (0x00C3)  Radio/product settings           ★★",
    "  DeviceName, EndProduct, ZigbeeTxPower,",
    "  BleTxPower, StepLiftConversion, StepTiltConversion",
    "",
    "type  (0x00D2)  Firmware/hardware info (read-only) ★★",
    "  MediaSoftRelease, Motor, Type, MotorSoftRelease, etc",
    "",
    "hmi   (0x00C2)  HMI config (often empty)          ★",
    "",
    "Usage:  config read motor",
    "        config dump radio radio-backup.cbor",
    "        config set motor Application Venetian",
]


def _int_arg(arg: str, default: Optional[int], usage: str) -> int:
    if not arg:
        if default is None:
            raise CommandError(f"Usage: {usage}")
        return default
    try:
        return int(arg, 0)
    except ValueError:
        raise CommandError(f"Usage: {usage}") from None


class App:
    def __init__(self, adapter: Optional[str] = None):
        self.adapter = adapter
        self.motor = Motor(on_disconnect=self._on_lost)
        self.target: str = ""
        self.pin: str = ""
        self.authenticated = False
        self.scan_results: list[ScanEntry] = []
        self.pending: Optional[str] = None     # danger-zone confirmation token
        self.pending_cfg: Optional[tuple[str, bytes]] = None
        self.at_prompt = False
        self.motors: list[MR.MotorEntry] = []
        self.motors_path: Optional[str] = None

    def _on_lost(self) -> None:
        self.authenticated = False
        msg = "\n  [!] BLE connection lost!\n"
        if self.at_prompt:
            msg += PROMPT
        sys.stdout.write(msg)
        sys.stdout.flush()

    # ── dispatch ────────────────────────────────────────────────

    async def execute(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        cmd, _, arg = line.partition(" ")
        cmd = cmd.lower()
        arg = arg.strip()

        pending, self.pending = self.pending, None
        pending_cfg, self.pending_cfg = self.pending_cfg, None

        handler = self.COMMANDS.get(cmd)
        if handler is None:
            raise CommandError(f"Unknown: '{cmd}'. Type 'help'.")

        if cmd.startswith("yes-"):
            await handler(self, arg, pending, pending_cfg)
        else:
            await handler(self, arg)

    # ── setup ──────────────────────────────────────────────────

    async def cmd_help(self, arg: str) -> None:
        print(HELP)

    async def cmd_status(self, arg: str) -> None:
        lines = [
            f"BLE Target:    {self.target or '(not set)'}",
            f"Connected:     {'YES' if self.motor.connected else 'no'}",
            f"Authenticated: {'YES' if self.authenticated and self.motor.connected else 'no'}",
            f"PIN:           {self.pin or '(not set)'}",
        ]
        if self.motor.connected and self.motor.entry:
            e = self.motor.entry
            lines.append(f"Device:        {e.name or '(unnamed)'} {e.mac or e.device.address}")
        box("Status", lines, 44)

    def print_motors(self) -> None:
        rows = []
        for i, b in enumerate(self.motors, 1):
            mac = b.mac if b.usable else "(no MAC/PIN)"
            rows.append(f"{i:3d}  {b.location[:28]:<28} {mac}")
        box("Motors", rows or ["(none)"], 62)

    async def cmd_motors(self, arg: str) -> None:
        if not self.motors:
            msg = f"No motors file loaded. Start with --motors FILE (or set ${MR.ENV_VAR})."
            if arg:
                raise CommandError(msg)
            info(msg)
            return
        if not arg:
            self.print_motors()
            print("  Use 'motors <#>' or 'motors <location>' to connect.")
            return
        motor = MR.find(self.motors, arg)
        if motor is None:
            raise CommandError(f"No motor '{arg}'. Use 'motors' to list them.")
        if not motor.usable:
            raise CommandError(f"{motor.location} has no MAC/PIN (QR, or EUI + pin) in the register.")
        info(f"Motor: {motor.location}")
        await self.cmd_target(motor.mac)
        await self.cmd_pin(motor.pin)
        await self.cmd_connect("")
        await self.cmd_auth("")

    def save_default_location(self) -> str:
        mac = P.normalize_mac(self.target)
        existing = MR.find_by_mac(self.motors, mac) if mac else None
        return existing.location if existing else ""

    async def cmd_save(self, arg: str) -> None:
        mac = P.normalize_mac(self.target)
        if not mac:
            raise CommandError("Set the motor MAC first: 'target <mac|eui64>' (macOS device IDs can't be saved).")
        if not self.pin:
            raise CommandError("Set the PIN first: 'pin <code>'.")
        if not arg:
            raise CommandError("Usage: save <location>")
        path = MR.save_path(self.motors_path)
        try:
            updated = MR.save_motor(path, arg, mac, self.pin)
            self.motors = MR.load_motors(path)
        except (OSError, ValueError) as e:
            raise CommandError(f"Could not save to {path}: {e}") from None
        self.motors_path = path
        ok(f"{'Updated' if updated else 'Saved'} {arg} ({mac}) in {path}")

    async def cmd_scan(self, arg: str) -> None:
        secs = SCAN_SECONDS
        show_all = False
        for tok in arg.split():
            if tok.lower() == "all":
                show_all = True
            else:
                try:
                    secs = float(tok)
                except ValueError:
                    raise CommandError("Usage: scan [seconds] [all]") from None
        info(f"Scanning for BLE devices ({secs:g} seconds)...")
        results = await scan(secs, self.adapter)
        shown = results if show_all else [e for e in results if e.is_somfy]
        self.scan_results = shown
        print()
        aw = max([17] + [len(e.mac or e.device.address) for e in shown])
        header = f"{'#':>3}  {'RSSI':>4}  {'MAC / Address':<{aw}}  {'Name':<20} Info"
        rows = []
        for i, e in enumerate(shown, 1):
            addr = e.mac or e.device.address
            extra = f"adv {P.hexstr(e.somfy.flags)}" if e.somfy and e.somfy.flags else ""
            if show_all and e.is_somfy:
                extra = ("Somfy " + extra).strip()  # mark motors among other devices
            rows.append(f"{i:3d}  {e.adv.rssi:4d}  {addr:<{aw}}  {(e.name or '(unnamed)')[:20]:<20} {extra}".rstrip())
        box("Scan Results", [header] + rows if rows else ["(none)"], 62)
        total_other = len(results) - len([e for e in results if e.is_somfy])
        if show_all:
            print(f"  Found {len(shown)} devices. Use 'target <#>' or 'target <mac>'.")
        else:
            print(f"  Found {len(shown)} Somfy motor(s) ({total_other} other BLE devices hidden; 'scan all' shows them).")
            if shown:
                print("  Use 'target <#>' or 'target <mac from label>'.")
        if IS_MACOS and any(not e.mac for e in shown):
            print("  (macOS hides MAC addresses; devices without one are shown by their macOS ID.)")

    async def cmd_target(self, arg: str) -> None:
        if not arg:
            raise CommandError("Usage: target <mac|#|address>")
        if arg.isdigit() and 1 <= int(arg) <= len(self.scan_results):
            e = self.scan_results[int(arg) - 1]
            self.target = e.mac or e.device.address
        else:
            mac = P.normalize_mac(arg) or P.mac_from_eui64_text(arg)
            if mac and P.normalize_mac(arg) is None:
                info(f"Treating {arg} as a Zigbee EUI64 -> BLE MAC {mac}")
            self.target = mac or arg
        print(f"  [OK] Target: {self.target}")

    async def cmd_pin(self, arg: str) -> None:
        if not arg:
            raise CommandError("Usage: pin <code>")
        try:
            P.pin_payload(arg)
        except ValueError as e:
            raise CommandError(str(e)) from None
        self.pin = arg
        print(f"  [OK] PIN: {self.pin}")

    async def _resolve_target(self) -> ScanEntry:
        for e in self.scan_results:
            if entry_matches(e, self.target):
                return e
        info(f"Looking for {self.target} (up to {FIND_SECONDS:g}s; motors advertise slowly)...")
        e = await find_device(self.target, timeout=FIND_SECONDS, adapter=self.adapter)
        if e is None:
            hint = " Is it powered and in range? Try 'scan'."
            if IS_MACOS and not P.normalize_mac(self.target):
                hint += " (macOS device IDs differ per computer; use the MAC from the label.)"
            raise CommandError(f"Device {self.target} not found.{hint}")
        return e

    async def cmd_connect(self, arg: str) -> None:
        if arg:
            await self.cmd_target(arg)
        if not self.target:
            somfy = [e for e in self.scan_results if e.is_somfy]
            if len(somfy) == 1:
                self.target = somfy[0].mac or somfy[0].device.address
                info(f"Using the only motor from the last scan: {self.target}")
            else:
                raise CommandError("No target. Use 'target <mac>' (or 'scan' first).")
        entry = await self._resolve_target()
        if self.motor.connected:
            await self.motor.disconnect()
        self.authenticated = False
        info(f"Connecting to {self.target}...")
        try:
            await self.motor.connect(entry)
        except (BleakError, OSError, asyncio.TimeoutError) as e:
            raise CommandError(f"Connection failed: {e or type(e).__name__}") from None
        ok("Connected!")
        if self.motor.has_char(P.UUID_AUTH):
            svc = self.motor.char(P.UUID_AUTH).service_uuid
            print(f"  [OK] Found Somfy service: {svc}")
        else:
            warn("No Somfy AUTH characteristic found -- is this a Sonesse2 motor?")
        if self.pin:
            print("  Next: auth")
        else:
            print("  Next: pin <code>, then auth")

    async def cmd_disconnect(self, arg: str) -> None:
        if not self.motor.connected:
            warn("Not connected")
            return
        await self.motor.disconnect()
        self.authenticated = False
        ok("Disconnected")

    async def cmd_auth(self, arg: str) -> None:
        if arg:
            await self.cmd_pin(arg)
        if not self.pin:
            raise CommandError("No PIN set")
        data = P.pin_payload(self.pin)
        info(f"PIN {int(self.pin)} -> {P.hexstr(data)}")
        await self.motor.write(P.UUID_AUTH, data)
        self.authenticated = True
        ok("Auth sent! Use 'identify' to verify.")

    # ── diagnostics ────────────────────────────────────────────

    async def _write(self, uuid: str, data: bytes, success: str) -> None:
        await self.motor.write(uuid, data)
        ok(success)

    async def cmd_identify(self, arg: str) -> None:
        await self._write(P.UUID_IDENTIFY, b"\x01", "Identify sent - motor should jog")

    async def cmd_services(self, arg: str) -> None:
        svcs = self.motor.services()
        lines = ["Confidence: ★★★=tested ★★=from RE ★=guessed ?=unknown", ""]
        for svc in sorted(svcs, key=lambda s: s.uuid):
            lines.append(P.service_label(svc.uuid) or svc.uuid)
            for ch in sorted(svc.characteristics, key=lambda c: c.uuid):
                props = ",".join(ch.properties)
                lab = P.char_label(ch.uuid)
                if lab and ch.uuid.lower().endswith(P.SOMFY_UUID_SUFFIX):
                    lines.append(f"  {ch.uuid[:8]}  {lab[1]:<3} {lab[0]:<24} [{props}]")
                elif lab:
                    lines.append(f"  {ch.uuid}  {lab[0]} [{props}]")
                else:
                    lines.append(f"  {ch.uuid}  ? [{props}]")
            lines.append("")
        if IS_MACOS:
            lines.append("(macOS hides the Generic Access/Attribute services 1800/1801)")
        box("BLE Services", lines, 62)

    async def cmd_info(self, arg: str) -> None:
        m = self.motor
        if not m.connected:
            raise NotConnected("Not connected")
        lines: list[str] = []

        async def text(uuid: str, label: str) -> None:
            v = await m.try_read(uuid)
            if v:
                lines.append(f"{label:<15}{v.decode('utf-8', errors='replace').rstrip(chr(0))}")

        await text(P.UUID_DEVICE_NAME, "Device Name:")
        if not lines and m.entry and m.entry.name:
            lines.append(f"{'Device Name:':<15}{m.entry.name} (from advertisement)")
        await text(P.UUID_HW_REV, "HW Revision:")
        await text(P.UUID_SW_REV, "SW Revision:")
        await text(P.UUID_MANUFACTURER, "Manufacturer:")
        v = await m.try_read(P.UUID_PNP_ID)
        if v:
            lines.append(f"{'PnP ID:':<15}{P.hexstr(v)}")
        v = await m.try_read(P.UUID_BATTERY)
        if v:
            lines.append(f"{'Battery:':<15}{v[0]}%")
        v = await m.try_read(P.UUID_BATTERY_STATE)
        if v:
            lines.append(f"{'Battery State:':<15}0x{v[0]:02X}")
        if m.entry and m.entry.mac:
            src = "advertisement" if m.entry.somfy else "address"
            lines.append(f"{'BLE MAC:':<15}{m.entry.mac} (from {src})")

        lines += ["", "Network (Zigbee):"]
        n_before = len(lines)
        v = await m.try_read(P.UUID_ZB_CHANNEL)
        if v:
            lines.append(f"  {'Channel:':<13}{v[0]}")
        v = await m.try_read(P.UUID_ZB_PAN)
        if v and len(v) >= 2:
            lines.append(f"  {'PAN ID:':<13}0x{int.from_bytes(v[:2], 'little'):04X}")
        v = await m.try_read(P.UUID_ZB_EUI64)
        if v and len(v) >= 8:
            lines.append(f"  {'EUI64:':<13}{P.eui64_str(v[:8])}")
            lines.append(f"  {'BLE MAC:':<13}{P.mac_from_eui64(v[:8])} (derived, removing FFFE)")
        v = await m.try_read(P.UUID_ZB_INSTALL_CODE)
        if v:
            lines.append(f"  {'Install Code:':<13}{P.hexstr(v)}")
        if len(lines) == n_before:
            lines.append("  (no data -- run 'auth' first)" if not self.authenticated else "  (no data)")
        v = await m.try_read(P.UUID_FW_VERSION)
        if v:
            lines.append(f"{'FW Release:':<15}{v.decode('utf-8', errors='replace').rstrip(chr(0))}")
        print()
        box("Device Information", lines, 44)

    # ── movement ───────────────────────────────────────────────

    async def cmd_up(self, arg: str) -> None:
        step = P.clamp(_int_arg(arg, 100, "up [step]"), 1, 500)
        info(f"Moving UP (step={step})")
        await self._write(P.UUID_MOVE_UP, P.move_payload(step), "Move up sent")

    async def cmd_down(self, arg: str) -> None:
        step = P.clamp(_int_arg(arg, 100, "down [step]"), 1, 500)
        info(f"Moving DOWN (step={step})")
        await self._write(P.UUID_MOVE_DOWN, P.move_payload(step), "Move down sent")

    async def _tilt(self, up: bool, arg: str) -> None:
        step = P.clamp(_int_arg(arg, 50, f"tilt-{'up' if up else 'down'} [step]"), 1, 500)
        info(f"Moving {'UP' if up else 'DOWN'} dimension 1 (step={step})")
        await self._write(P.UUID_MOVE_UP if up else P.UUID_MOVE_DOWN,
                          P.move_dimension_payload(step, dimension=1), "Dimensioned move sent")

    async def cmd_tilt_up(self, arg: str) -> None:
        await self._tilt(True, arg)

    async def cmd_tilt_down(self, arg: str) -> None:
        await self._tilt(False, arg)

    async def cmd_orient(self, arg: str) -> None:
        pct = P.clamp(_int_arg(arg, None, "orient <0-100>"), 0, 100)
        info(f"Going to orientation {pct}%")
        await self._write(P.UUID_ORIENTATION, P.orient_payload(pct), "Orientation command sent")

    async def cmd_tilt_read(self, arg: str) -> None:
        v = await self.motor.read(P.UUID_TILT_POS)
        print(f"  [OK] tilt pos raw ({len(v)} bytes): {P.hexstr(v)}")

    async def cmd_stop(self, arg: str) -> None:
        await self._write(P.UUID_STOP, b"\x01", "Stop sent")

    async def cmd_goto(self, arg: str) -> None:
        pos = P.clamp(_int_arg(arg, None, "goto <0-32767>"), 0, 32767)
        info(f"Going to position {pos}")
        await self._write(P.UUID_GOTO_POS, P.goto_payload(pos), "Goto position sent")

    async def cmd_open(self, arg: str) -> None:
        await self._write(P.UUID_OPEN, b"\x01", "Open sent")

    async def cmd_close(self, arg: str) -> None:
        await self._write(P.UUID_CLOSE, b"\x01", "Close sent")

    # ── calibration ────────────────────────────────────────────

    async def cmd_range(self, arg: str) -> None:
        mode = arg.lower()
        if mode not in P.RANGE_MODES:
            raise CommandError("Usage: range start|half|full")
        info(f"Configure range: {mode}")
        await self._write(P.UUID_CFG_RANGE, P.RANGE_MODES[mode], "Range config sent")

    async def cmd_limit(self, arg: str) -> None:
        which = arg.lower()
        if which not in P.LIMITS:
            raise CommandError("Usage: limit up|down")
        info(f"Setting {which} limit at current position")
        await self._write(P.UUID_SET_LIMIT, P.LIMITS[which], "Limit set!")

    async def cmd_dir(self, arg: str) -> None:
        d = arg.lower()
        if d not in P.DIRECTIONS:
            raise CommandError("Usage: dir cw|ccw")
        info(f"Setting direction: {d}")
        await self._write(P.UUID_SET_DIR, P.DIRECTIONS[d], "Direction set!")

    # ── danger zone ────────────────────────────────────────────

    def _danger_box(self, lines: list[str]) -> None:
        print()
        print("  ╔════════════════════════════════════════╗")
        for line in lines:
            print(f"  ║  {line:<38}║")
        print("  ╚════════════════════════════════════════╝")

    async def cmd_factory_reset(self, arg: str) -> None:
        self._danger_box(["WARNING: FACTORY RESET", "Erases limits, network, all settings",
                          "Motor enters programming mode 3 min", "Type 'yes-reset' to confirm"])
        self.pending = "yes-reset"

    async def cmd_leave_network(self, arg: str) -> None:
        self._danger_box(["WARNING: LEAVE NETWORK", "Motor leaves Zigbee, will try rejoin",
                          "Type 'yes-leave' to confirm"])
        self.pending = "yes-leave"

    async def cmd_delivery_mode(self, arg: str) -> None:
        self._danger_box(["WARNING: DELIVERY MODE", "Motor switches OFF until its physical",
                          "button is pressed (often hidden)", "Type 'yes-delivery' to confirm"])
        self.pending = "yes-delivery"

    @staticmethod
    def _check_pending(token: str, pending: Optional[str], ask: str) -> None:
        if pending != token:
            raise CommandError(f"Nothing to confirm. Run '{ask}' first; '{token}' must be the next command.")

    async def cmd_yes_reset(self, arg: str, pending, pending_cfg) -> None:
        self._check_pending("yes-reset", pending, "factory-reset")
        info("Sending factory reset...")
        await self._write(P.UUID_FACTORY_RST, b"\x01", "Factory reset sent!")
        print("  Enable permit-join on coordinator now!")

    async def cmd_yes_leave(self, arg: str, pending, pending_cfg) -> None:
        self._check_pending("yes-leave", pending, "leave-network")
        info("Sending leave network...")
        await self._write(P.UUID_LEAVE_NET, b"\x01", "Leave network sent!")
        print("  Enable permit-join now.")

    async def cmd_yes_delivery(self, arg: str, pending, pending_cfg) -> None:
        self._check_pending("yes-delivery", pending, "delivery-mode")
        await self._write(P.UUID_DELIVERY, b"\x01", "Delivery mode sent")

    # ── config files ───────────────────────────────────────────

    async def cmd_config(self, arg: str) -> None:
        sub, _, rest = arg.partition(" ")
        sub = sub.lower()
        rest = rest.strip()
        if sub == "list":
            print()
            box("Config Files (CBOR, via WriteData on 00040001)", CONFIG_LIST, 58)
        elif sub == "read":
            name = self._file_name(rest, "config read motor|radio|type|hmi")
            data = await self._config_fetch(name)
            ok(f"Got {len(data)} bytes, decoding CBOR:")
            lines, left = C.format_config(data)
            if left:
                lines.append(f"({left} bytes not decoded)")
            print("  ┌─────────────────────────────────────────────")
            for line in lines:
                print(f"  │   {line}")
            print("  └─────────────────────────────────────────────")
        elif sub == "dump":
            parts = rest.split(maxsplit=1)
            name = self._file_name(parts[0] if parts else "", "config dump motor|radio|type|hmi [out.cbor]")
            data = await self._config_fetch(name)
            ok(f"Got {len(data)} bytes:")
            for line in hexdump(data):
                print(f"  {line}")
            if len(parts) > 1:
                path = os.path.expanduser(parts[1])
                with open(path, "wb") as f:
                    f.write(data)
                ok(f"Saved to {path}")
        elif sub == "set":
            self._config_set(rest)
        else:
            raise CommandError("Usage: config list|read|dump|set")

    @staticmethod
    def _file_name(name: str, usage: str) -> str:
        name = name.lower()
        if not name:
            raise CommandError(f"Usage: {usage}")
        if name not in P.CONFIG_FILES:
            raise CommandError("Unknown file. Use: motor, radio, type, hmi")
        return name

    async def _config_fetch(self, name: str) -> bytes:
        fid = P.CONFIG_FILES[name]
        m = self.motor
        if not m.connected:
            raise NotConnected("Not connected")
        info(f"Reading {name} config (0x{fid:04X})...")
        steps = [
            ("OPEN (read)", P.cfg_open(fid, write=False)),
            ("READ", P.cfg_read(fid)),
        ]
        try:
            for label, payload in steps:
                info(f"{label}: {P.hexstr(payload)}")
                await m.write(P.UUID_WRITEDATA, payload)
                await asyncio.sleep(CFG_READ_STEP_DELAY)
            info("Fetching data...")
            data = await m.read(P.UUID_WRITEDATA)
        finally:
            if m.connected:
                await asyncio.sleep(CFG_READ_STEP_DELAY)
                try:
                    await m.write(P.UUID_WRITEDATA, P.cfg_close(fid))
                except (BleakError, OSError, CharNotFound):
                    warn("CLOSE failed")
        if not data:
            raise CommandError("Read returned 0 bytes (is the motor authenticated? try 'auth')")
        return data

    def _config_set(self, rest: str) -> None:
        parts = rest.split(None, 2)
        if len(parts) < 3:
            raise CommandError("Usage: config set <file> <key> <value>")
        name = self._file_name(parts[0], "config set <file> <key> <value>")
        key, value_text = parts[1], parts[2].strip()
        value = C.parse_cli_value(value_text)
        payload = C.config_set_payload(key, value)
        info(f"Setting {name}.{key} = {value_text}")
        info(f"CBOR ({len(payload)} bytes): {P.hexstr(payload)}")
        warn("This writes to motor config via CBOR protocol.")
        warn("Type 'yes-config-write' to confirm (must be the next command).")
        self.pending_cfg = (name, payload)

    async def cmd_yes_config_write(self, arg: str, pending, pending_cfg) -> None:
        if pending_cfg is None:
            raise CommandError("No pending config write. Use 'config set' first; "
                               "'yes-config-write' must be the next command.")
        name, payload = pending_cfg
        fid = P.CONFIG_FILES[name]
        m = self.motor
        info("Opening for write...")
        await m.write(P.UUID_WRITEDATA, P.cfg_open(fid, write=True))
        await asyncio.sleep(CFG_WRITE_STEP_DELAY)
        info("Writing CBOR data...")
        try:
            await m.write(P.UUID_WRITEDATA, P.cfg_write(payload))
        except (BleakError, OSError):
            err("Write data failed")
            await m.write(P.UUID_WRITEDATA, P.cfg_close(fid))
            raise CommandError("Config write failed") from None
        await asyncio.sleep(CFG_WRITE_STEP_DELAY)
        info("Closing file...")
        await m.write(P.UUID_WRITEDATA, P.cfg_close())
        await asyncio.sleep(CFG_WRITE_STEP_DELAY)
        info("Checking status...")
        for _ in range(FILESTATUS_POLLS):
            st = await m.try_read(P.UUID_FILESTATUS)
            if st and P.file_status_ok(st):
                ok("Config written! Power-cycle the motor for changes to take effect.")
                return
            await asyncio.sleep(CFG_WRITE_STEP_DELAY)
        warn("FileStatus did not confirm (may still have worked).")

    # ── raw access / helpers ───────────────────────────────────

    async def cmd_write(self, arg: str) -> None:
        prefix, _, hexpart = arg.partition(" ")
        if not prefix or not hexpart.strip():
            raise CommandError("Usage: write <uuid-prefix> <hex bytes...>")
        try:
            uuid = P.resolve_uuid(prefix)
            data = P.parse_hex(hexpart)
        except ValueError as e:
            raise CommandError(str(e)) from None
        print(f"  [..] Writing to {prefix}: {P.hexstr(data)}")
        await self._write(uuid, data, "Write succeeded")

    async def cmd_read(self, arg: str) -> None:
        if not arg:
            raise CommandError("Usage: read <uuid-prefix>  e.g.: read 00000007")
        try:
            uuid = P.resolve_uuid(arg)
        except ValueError as e:
            raise CommandError(str(e)) from None
        print(f"  [..] Reading {arg}...")
        v = await self.motor.read(uuid)
        print(f"  [OK] {len(v)} bytes: {P.hexstr(v)}")
        if v and all(32 <= b < 127 for b in v):
            print(f"       ASCII: {v.decode('ascii')}")

    async def cmd_calibration(self, arg: str) -> None:
        values = {"on": 2, "off": 0}
        if arg not in values:
            raise CommandError("Usage: calibration on|off")
        print("  Run via MQTT:")
        print("  mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \\")
        print(f"    -m '{{\"write\":{{\"cluster\":258,\"options\":{{}},\"payload\":{{\"23\":{{\"value\":{values[arg]},\"type\":24}}}}}}}}'")

    async def cmd_wizard(self, arg: str) -> None:
        print()
        box("Calibration Wizard", WIZARD, 45)

    COMMANDS: dict = {}


App.COMMANDS = {
    "help": App.cmd_help, "?": App.cmd_help,
    "status": App.cmd_status,
    "scan": App.cmd_scan,
    "motors": App.cmd_motors,
    "save": App.cmd_save,
    "target": App.cmd_target,
    "pin": App.cmd_pin,
    "connect": App.cmd_connect,
    "disconnect": App.cmd_disconnect, "dc": App.cmd_disconnect,
    "auth": App.cmd_auth,
    "identify": App.cmd_identify, "id": App.cmd_identify,
    "services": App.cmd_services, "svc": App.cmd_services,
    "info": App.cmd_info,
    "up": App.cmd_up,
    "down": App.cmd_down,
    "tilt-up": App.cmd_tilt_up, "tup": App.cmd_tilt_up,
    "tilt-down": App.cmd_tilt_down, "tdown": App.cmd_tilt_down,
    "orient": App.cmd_orient,
    "tilt-read": App.cmd_tilt_read,
    "stop": App.cmd_stop, "s": App.cmd_stop,
    "goto": App.cmd_goto,
    "open": App.cmd_open,
    "close": App.cmd_close,
    "range": App.cmd_range,
    "limit": App.cmd_limit,
    "dir": App.cmd_dir,
    "factory-reset": App.cmd_factory_reset,
    "yes-reset": App.cmd_yes_reset,
    "leave-network": App.cmd_leave_network,
    "yes-leave": App.cmd_yes_leave,
    "delivery-mode": App.cmd_delivery_mode,
    "yes-delivery": App.cmd_yes_delivery,
    "config": App.cmd_config,
    "yes-config-write": App.cmd_yes_config_write,
    "calibration": App.cmd_calibration,
    "write": App.cmd_write,
    "read": App.cmd_read,
    "wizard": App.cmd_wizard,
}


# ─── Runner: asyncio loop in a background thread ──────────────────
#
# The prompt (input()/readline) lives on the main thread so line editing and
# Ctrl-C behave normally on every OS; BLE work runs on the loop thread.

class Runner:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="ble-loop", daemon=True)
        self.thread.start()

    def run(self, coro: Awaitable[T]) -> T:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)  # type: ignore[arg-type]
        try:
            return fut.result()
        except KeyboardInterrupt:
            fut.cancel()
            try:
                fut.result(timeout=5)
            except BaseException:
                pass
            raise

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)


def ask_save_location(app: App, line: str) -> str:
    """A bare 'save' asks for the location here, on the main thread."""
    if line.strip().lower() != "save" or not P.normalize_mac(app.target) or not app.pin:
        return line
    default = app.save_default_location()
    try:
        name = input(f"  Location{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        print()
        name = ""
    name = name or default
    return f"save {name}" if name else line


def run_command(runner: Runner, app: App, line: str) -> bool:
    """Execute one command line; returns False if it failed."""
    try:
        line = ask_save_location(app, line)
        runner.run(app.execute(line))
        return True
    except CommandError as e:
        err(str(e))
    except NotConnected:
        err("Not connected. Use 'connect' first.")
    except CharNotFound as e:
        err(f"Characteristic not found: {e.args[0]} (not supported by this motor?)")
    except BluetoothUnavailable as e:
        err(str(e))
    except (BleakError, OSError, asyncio.TimeoutError) as e:
        msg = str(e) or type(e).__name__
        err(f"BLE error: {msg}")
        low = msg.lower()
        if "turned off" in low or "powered off" in low or "not available" in low or "no bluetooth" in low:
            print("  (Is Bluetooth switched on? See the setup doc for your OS.)")
        if not app.authenticated and app.motor.connected:
            print("  (not authenticated yet -- run 'auth' first?)")
    except KeyboardInterrupt:
        print()
        warn("Interrupted")
    return False


def setup_readline() -> None:
    try:
        import readline  # noqa: F401  (GNU readline / libedit on macOS & Linux)
    except ImportError:
        return  # Windows: the console provides arrow-key history itself
    import atexit
    hist = os.path.join(os.path.expanduser("~"), ".somfy_ble_history")
    try:
        readline.read_history_file(hist)
    except (OSError, PermissionError):
        pass
    readline.set_history_length(500)

    def _save() -> None:
        try:
            readline.write_history_file(hist)
        except OSError:
            pass
    atexit.register(_save)


def banner() -> None:
    print()
    print("╔══════════════════════════════════════════╗")
    print("║   Somfy Sonesse2 BLE Control Tool        ║")
    print(f"║   native {__version__:<8} {sys.platform:<23}║")
    print("╠══════════════════════════════════════════╣")
    print("║  Use 'help' to see available commands    ║")
    print("╚══════════════════════════════════════════╝")
    print()


def repl(runner: Runner, app: App) -> int:
    setup_readline()
    while True:
        app.at_prompt = True
        try:
            line = input(PROMPT)
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print()
            continue
        finally:
            app.at_prompt = False
        if line.strip().lower() in ("quit", "exit", "q"):
            return 0
        run_command(runner, app, line)


# Commands that don't need a BLE connection.
_OFFLINE_COMMANDS = {"save", "scan", "help", "?", "wizard", "status", "target", "pin", "calibration"}


def _needs_link(line: str) -> bool:
    w = line.lower().split()
    if not w or w[0] in _OFFLINE_COMMANDS:
        return False
    if w[:2] == ["config", "list"] or w[:2] == ["config", "set"]:
        return False
    if w == ["motors"]:
        return False
    return True


def should_auto_connect(commands: list[str], interactive: bool) -> bool:
    """With --target: connect (and auth) up front unless the user drives that
    themselves or nothing they asked for needs a connection."""
    if any(c.lower().split()[:1] == ["connect"] or (len(c.split()) > 1 and c.lower().split()[0] == "motors")
           for c in commands):
        return False
    if not commands:
        return interactive
    return any(_needs_link(c) for c in commands)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="somfy-ble",
        description="Configure and calibrate Somfy Sonesse2 motors over Bluetooth LE.",
        epilog="Examples:\n"
               "  somfy-ble                                   interactive CLI\n"
               "  somfy-ble scan\n"
               "  somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 identify\n"
               "  somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 config read motor\n"
               "  somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 'info; config read motor'\n"
               "  somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 -i      connect+auth, then interactive",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("words", nargs="*", metavar="COMMAND",
                    help="CLI command to run, e.g. `info` or `config read motor`; separate "
                         "several with ';' (quoted). Without a command, starts the interactive prompt.")
    ap.add_argument("-t", "--target", help="motor MAC from the label (or scan address)")
    ap.add_argument("-p", "--pin", help="PIN from the motor label")
    ap.add_argument("-i", "--interactive", action="store_true",
                    help="stay in the interactive prompt after running COMMANDs / connecting")
    ap.add_argument("-m", "--motors", metavar="FILE",
                    help="motor register JSON (location + label QR, or EUI + pin, per motor) for the "
                         f"'motors' menu; default ${MR.ENV_VAR}, else motors.json or "
                         "motors/motors.json in the current directory")
    ap.add_argument("--adapter", help="Bluetooth adapter to use (Linux only, e.g. hci1)")
    ap.add_argument("--version", action="version", version=f"somfy-ble {__version__}")
    args = ap.parse_args(argv)
    args.commands = split_commands(args.words)
    return args


def split_commands(words: list[str]) -> list[str]:
    """['config', 'read', 'motor'] -> ['config read motor'];
    ['info; config read motor'] -> ['info', 'config read motor']."""
    return [c.strip() for c in " ".join(words).split(";") if c.strip()]


def load_motors(app: App, path: Optional[str]) -> None:
    path = path or MR.default_path()
    app.motors_path = path
    if not path:
        return
    try:
        app.motors = MR.load_motors(path)
    except (OSError, ValueError) as e:
        warn(f"Could not load motors from {path}: {e}")


def choose_motor(app: App) -> Optional[str]:
    """Startup menu: returns a 'motors <#>' command, or None to skip."""
    if not any(b.usable for b in app.motors):
        return None
    app.print_motors()
    while True:
        try:
            choice = input("  Connect to motor # (Enter to skip): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if not choice:
            return None
        motor = MR.find(app.motors, choice)
        if motor and motor.usable:
            return f"motors {app.motors.index(motor) + 1}"
        err("Pick one of the numbered motors with a MAC and PIN.")


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    args = parse_args(argv)
    app = App(adapter=args.adapter)
    load_motors(app, args.motors)
    runner = Runner()
    interactive = args.interactive or not args.commands
    failed = False
    try:
        if interactive:
            banner()
        setup: list[str] = []
        if args.target:
            setup.append(f"target {args.target}")
        if args.pin:
            setup.append(f"pin {args.pin}")
        if args.target and should_auto_connect(args.commands, interactive):
            setup.append("connect")
            if args.pin:
                setup.append("auth")
        if interactive and not args.target and not args.commands:
            picked = choose_motor(app)
            if picked:
                setup.append(picked)
        for line in setup + list(args.commands):
            if interactive or len(setup) + len(args.commands) > 1:
                print(f"{PROMPT}{line}")
            if not run_command(runner, app, line):
                failed = True
                if not interactive:
                    break
        if interactive:
            if args.commands or setup:
                print()
            rc = repl(runner, app)
        else:
            rc = 1 if failed else 0
    finally:
        try:
            runner.run(app.motor.disconnect())
        except BaseException:
            pass
        runner.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())
