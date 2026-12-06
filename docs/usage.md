# Usage & Calibration

[← Back to README](../README.md)

The same `somfy>` CLI is available two ways:

- **Native tool** (`somfy-ble`): runs on your computer and uses its Bluetooth. Set it up
  for [macOS](setup-macos.md), [Linux](setup-linux.md) or [Windows](setup-windows.md).
- **ESP32 adapter**: runs on an ESP32 that you reach over a serial terminal. See
  [esp32.md](esp32.md).

All examples below work in both unless noted.

- [Starting the native tool](#starting-the-native-tool)
- [Motor label](#motor-label)
- [CLI reference](#cli-reference)
- [Typical workflows](#typical-workflows) -- recovering lost limits, fixing Venetian tilt,
  factory reset, pairing
- [Troubleshooting](#troubleshooting)
- [Zigbee diagnostics](#zigbee-diagnostics-via-zigbee2mqtt)
- [Differences between the native tool and the ESP32 firmware](#differences-between-the-native-tool-and-the-esp32-firmware)

## Starting the native tool

```bash
somfy-ble                                  # interactive somfy> prompt
somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456   # connect + auth first, then the prompt
```

You can also run commands straight from your shell, which is handy for scripts and quick
checks. With `-t`/`-p` it connects and authenticates first, runs the command(s), and
exits. The exit code is non-zero if a command failed:

```bash
somfy-ble scan
somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 identify
somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 config read motor
somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 'info; config dump motor motor-backup.cbor'
somfy-ble -t 4C:C2:06:AA:BB:CC -p 123456 -i info     # run, then stay interactive
```

Separate several commands with `;` (quote them so the shell doesn't treat `;` itself).
Leave the prompt with `quit` or Ctrl-D. Ctrl-C at the prompt clears the line, and Ctrl-C
during a command (e.g. a long scan) cancels it.

### Picking a motor from a register

If you keep a motor register (a JSON list like `motors/motors.json`, one entry per motor
with its `location` and the text of the label's QR code in `qr`), the tool reads the BLE
MAC (`B:` field) and PIN (`P:` field) from the QR data, so you don't have to type them.

Instead of the QR text you can give `eui48` (BLE MAC) or `eui64` (Zigbee address) plus
`pin`; these override the QR if both are present:

```json
[
  {"location": "Bed 3", "qr": "Z:4CC206FFFEAABBCC$I:...$D:202%B:4CC206AABBCC$P:123456%M:1220$F:0036"},
  {"location": "Lounge", "eui48": "4C:C2:06:AA:BB:CD", "pin": "123456"},
  {"location": "Study", "eui64": "4CC206FFFEAABBCE", "pin": "123456"}
]
```

The register is loaded from `--motors FILE` (`-m`), else `$SOMFY_BLE_MOTORS`, else
`motors.json` or `motors/motors.json` in the current directory. Starting `somfy-ble`
with no target or command then shows a numbered menu; pick a motor to connect and
authenticate, or press Enter to skip. At the prompt, `motors` lists them again and
`motors <#|location>` connects to one:

```bash
somfy-ble                          # menu of motors, then the prompt
somfy-ble -m ~/motors.json 'motors bed 3; identify'
```

To add a motor (or update the location/PIN of one already listed under the same MAC),
use `save`. It asks for the location if you don't give one, and creates `motors.json` in
the current directory if no motors file exists yet:

```bash
somfy-ble -t 4CC20630C2C4 -p 650054 save              # prompts: Location:
somfy-ble -t 4CC20630C2C4 -p 650054 save Master bedroom
```

`-t` accepts the BLE MAC from the label, the Zigbee EUI64 (`4CC206FFFEAABBCC`, as shown
in zigbee2mqtt), or a scan address. Use `--adapter hci1` to pick a Bluetooth adapter on
Linux. `somfy-ble --help` lists everything.

## Motor Label

Before using the tool, locate the label on your motor (usually on the tube head or body).
You need:

- **PIN code** -- numeric code (e.g. `123456`), used for BLE authentication
- **EUI48** -- BLE MAC address (e.g. `4C:C2:06:AA:BB:CC`)
- **EUI64** -- Zigbee IEEE address (e.g. `4CC206FFFEAABBCC`)

If you can't read the label but know the Zigbee EUI64 (visible in zigbee2mqtt), the BLE
MAC is usually the EUI64 with the `FFFE` middle bytes removed:

```
Zigbee: 4CC206 FFFE AABBCC
BLE:    4C:C2:06:AA:BB:CC
```

## CLI Reference

The CLI supports command history (arrow up/down) and line editing. The native tool uses
your terminal's normal line editing and keeps history across sessions in
`~/.somfy_ble_history`. On the ESP32, backspace and Ctrl-U clear the line and Ctrl-A
recalls the last command. (In `screen`, `picocom` and `minicom`, Ctrl-A is their own
prefix key -- press Ctrl-A then A to send it to the CLI.)

### Setup Commands

```
motors [#|location]     List motors from the register, or connect + auth to one
                        (native only; see "Picking a motor from a register")
save [location]         Save target + PIN to the motors file (native only;
                        asks for the location if not given)
scan [secs] [all]       Scan for nearby motors (native: 10 s, Somfy motors only
                        unless 'all'; ESP32: 5 s, all devices)
target <mac|#>          Set target by MAC address or scan result number
                        (native also accepts the Zigbee EUI64)
pin <code>              Set PIN code (from motor label)
connect [target]        Connect to target motor via BLE (native: optional target;
                        with no target, uses the only motor from the last scan)
disconnect              Disconnect
auth                    Authenticate with PIN (required before any control)
status                  Show connection status
```

### Diagnostics

```
identify                Make the motor jog (brief up/down) to identify itself
services                List all BLE services with annotated characteristics
                        (shows confidence levels and labels for known UUIDs)
info                    Read device info: name, manufacturer, firmware, battery,
                        Zigbee channel, PAN ID, EUI64, install code
```

### Movement

```
up [step]               Move up (step: 1-500, default 100)
down [step]             Move down (step: 1-500, default 100)
tilt-up [step]          Jog secondary/tilt dimension up (default 50)
tilt-down [step]        Jog secondary/tilt dimension down (default 50)
orient <0-100>          Go to slat orientation percentage
tilt-read               Read raw slat orientation characteristic
stop                    Stop motor movement
goto <pos>              Go to position (0 = fully open, 32767 = fully closed)
open                    Full open (venetian blinds, not on all motors)
close                   Full close (venetian blinds, not on all motors)
```

### Calibration

```
range start             Begin range configuration (required before setting limits)
range half              Half range mode
range full              Full range mode
limit up                Set current lift position as UPPER end limit
limit down              Set current lift position as LOWER end limit
dir cw                  Set motor direction to clockwise
dir ccw                 Set motor direction to counter-clockwise
```

For Venetian tilt, the TaHoma Pro validation flow does **not** use `limit up/down`.
It starts range capture with `range start`, moves the secondary/tilt dimension through
its travel, then saves with `range full` (or `range half` for half-range variants).

### Config Files

Read and write the motor's internal CBOR configuration files.

```
config list             Show available config files with descriptions
config read <file>      Read and decode a config file (pretty-printed CBOR)
config dump <file> [out.cbor]
                        Raw hex dump of a config file; the native tool can also
                        save it to a file as a backup (ESP32: prints the raw
                        read/write commands to do it by hand)
config set <file> <key> <value>
                        Set a field in a config file (with confirmation)
                        Requires typing 'yes-config-write' to confirm
                        (native: as the very next command)

Files: motor, radio, type, hmi
```

Example:

```
somfy> config read motor
  [OK] Got 245 bytes, decoding CBOR:
  ┌─────────────────────────────────────────────
  │ Application: "Roller" (writable)
  │        enum: Roller, Venetian, Zebra, Sheer
  │ LiftRange: 4635 (writable, 480-48000 pulse)
  │ ReversedDirection: false (writable)
  │ IntermediatePositionsLift: [16 items]
  └─────────────────────────────────────────────

somfy> config set motor Application Venetian
  [..] Setting motor.Application = Venetian
  [..] CBOR (21 bytes): A1 6B 41 70 70 6C 69 ...
  [!] This writes to motor config via CBOR protocol.
  [!] Type 'yes-config-write' to confirm.

somfy> yes-config-write
  [OK] Config written! Power-cycle the motor for changes to take effect.
```

After changing a roller-configured venetian motor, a later read should look more like:

```
somfy> config read motor
  │ Application: "Venetian" (writable)
  │        enum: Roller, Venetian, Zebra, Sheer
  │ LiftRange: null (writable, 480-48000 pulse)
  │ TiltRange: null (writable, 120-480 pulse)
  │ ReversedDirection: false (writable)
```

The `null` ranges mean the motor must be recalibrated before Zigbee movement commands
will work again.

### Raw BLE Access

For exploring unknown characteristics or debugging.

```
read <prefix>           Read a characteristic by UUID prefix
                        e.g.: read 00000007
write <prefix> <hex>    Write raw bytes to a characteristic
                        e.g.: write 00000007 01
                        e.g.: write 0001000a 00 01
```

### Zigbee Helpers

```
calibration on|off      Show MQTT command for Zigbee calibration mode
```

### Danger Zone

Each of these only arms a confirmation. The matching `yes-...` must be the **very next**
command; anything else in between cancels it.

```
factory-reset           Full factory reset (erases limits, network, all settings)
                        Confirm with 'yes-reset'
leave-network           Leave current Zigbee network (motor will try to rejoin)
                        Confirm with 'yes-leave'
delivery-mode           Switch motor off until its physical button is pressed
                        Confirm with 'yes-delivery'
```

### Other

```
help                    Show command list
wizard                  Show step-by-step calibration guide
quit                    Exit (native tool; also Ctrl-D)
```

## Typical Workflows

### Recovering a motor that stopped responding after power outage

This is the most common scenario. The motor is on the Zigbee network, LED blinks on
commands, but it won't move. The `configStatus` attribute reads with bit 0 = 0
(not operational) and position attributes return errors.

```
somfy> scan
  (find your motor in the list)

somfy> target AA:BB:CC:DD:EE:FF
somfy> pin 123456
somfy> connect
somfy> auth
somfy> identify
  (motor should jog -- confirms BLE auth works)

somfy> range start
somfy> down 100
  (repeat 'down 100' until the blind reaches the desired lower position)
  (use 'down 10' for fine adjustment near the end)
somfy> limit down

somfy> up 100
  (repeat 'up 100' until the blind reaches the desired upper position)
somfy> limit up

somfy> dir cw
  (if the motor moved the wrong direction, use 'dir ccw' instead)
```

After setting limits, the motor should become operational again and respond to Zigbee
commands from zigbee2mqtt / Home Assistant / ZHA.

### Fixing tilt on a Venetian motor

If your Venetian motor has working lift (up/down) but tilt doesn't work, check the
Application type:

```
somfy> config read motor
  (look for Application: "Roller")

somfy> config set motor Application Venetian
somfy> yes-config-write
  (power-cycle the motor after this)
```

After the power-cycle, read the config again. If `LiftRange` and `TiltRange` are `null`,
recalibrate lift using:

```
somfy> range start
somfy> down 100
  (repeat until lower limit, use smaller steps near the end)
somfy> limit down
somfy> up 100
  (repeat until upper limit)
somfy> limit up
```

Then try to populate `TiltRange` using the app-derived secondary-dimension commands:

```
somfy> range start
somfy> tilt-down 50
  (repeat until one tilt end is reached; use smaller steps near the end)
somfy> tilt-up 50
  (repeat until the opposite tilt end is reached)
somfy> range full
somfy> config read motor
  (check whether TiltRange is now populated)
```

This mirrors the app's validation action sequence:

```
SomfyConfigureRangeStart -> ConfigureRangeStart -> 0001000B: 00 00
SomfyConfigureRange      -> ConfigureRangeFull  -> 0001000B: 00 01
```

For half-range variants, the final command is `range half` (`0001000B: 00 02`).

If `tilt-up` / `tilt-down` do not move the slats, use raw writes to try explicit
dimension+mode release (`release=2`, `dimension=1`, `mode=2`):

```
somfy> write 00010008 32 00 02 01 02  # secondary down, step 50
somfy> write 00010009 32 00 02 01 02  # secondary up, step 50
```

Once `TiltRange` is populated, test direct orientation:

```
somfy> orient 0
somfy> orient 100
```

If BLE orientation works but Zigbee still does not, check whether the motor left the
Zigbee network during the config/range changes. Enable permit-join and let it rejoin,
then re-interview if zigbee2mqtt still exposes stale roller-only state.

Then test from zigbee2mqtt using the `_1` endpoint values exposed by Somfy devices:

```bash
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' -m '{"state_1": "OPEN"}'
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' -m '{"tilt_1": 50}'
```

### Factory reset and re-pair to zigbee2mqtt

If the motor is in a completely broken state and you want to start fresh:

```
somfy> target AA:BB:CC:DD:EE:FF
somfy> pin 123456
somfy> connect
somfy> auth
somfy> factory-reset
somfy> yes-reset
```

The motor will:
1. Erase all settings (limits, network, direction, speed)
2. Enter programming mode for 3 minutes (LED blinks amber)
3. Attempt to join a Zigbee network

On your coordinator, enable permit-join within those 3 minutes:

```bash
# zigbee2mqtt via MQTT
mosquitto_pub -t 'zigbee2mqtt/bridge/request/permit_join' -m '{"value": true, "time": 180}'
```

After it joins, set limits via BLE (see workflow above).

### Pairing a brand-new motor to zigbee2mqtt

New Somfy motors ship as their own Zigbee network coordinator. They won't join your
network until told to leave their own:

```
somfy> scan
somfy> target <mac>
somfy> pin <pin from label>
somfy> connect
somfy> auth
somfy> leave-network
somfy> yes-leave
```

Enable permit-join on your coordinator. The motor should appear within seconds.

### Inspecting motor details

```
somfy> info
  ┌─ Device Information ───────────────────────
  │ Device Name:   Sonesse2 40 Zigbee
  │ HW Revision:   ...
  │ Manufacturer:  Somfy
  │ Battery:       100%
  │
  │ Network (Zigbee):
  │   Channel:     11
  │   PAN ID:      0x1A62
  │   EUI64:       4CC206FF:FEAABBCC
  │   BLE MAC:     4C:C2:06:AA:BB:CC (derived, removing FFFE)
  └──────────────────────────────────────────
```

## Troubleshooting

### No prompt, or garbled output in the terminal (ESP32)

- Press Enter -- if you connected after boot, the banner has already scrolled past.
- Make sure the terminal is set to **115200** baud.
- Box-drawing characters (`┌─│`) showing as junk means the terminal isn't using UTF-8
  (PuTTY: **Window → Translation → UTF-8**).
- Nothing at all: check you opened the right port (`./flash.sh --list-ports` or
  `.\flash.ps1 -ListPorts`) and that no other program has it open.

### Motor doesn't show up in BLE scan

- Ensure the motor has power (mains connected or battery charged)
- Motors advertise only every few seconds; scan longer (`scan 20`)
- Native tool: check Bluetooth is on and (macOS) that your terminal app is allowed to use
  it -- see the setup page for your OS. `scan all` shows whether *anything* is found.
- Press the PROG button on the motor head (if accessible) to wake BLE
- BLE range to the motor head inside the tube is limited; bring the computer/ESP32
  within 2-3 meters of the motor
- The motor may only advertise BLE for a limited time after power-on; try
  power-cycling the motor

### Connection fails

- Make sure no other BLE client is connected (phone, ESPHome proxy, etc.)
- BLE connections are 1:1; only one client can connect at a time
- Try power-cycling the motor, then connect within 30 seconds

### `Read Not Permitted` / `Write Not Permitted`, or `info` shows no Zigbee data

The motor only allows most reads (firmware version, Zigbee details, config files) and all
writes after `auth`. Set the PIN and run `auth` (or start with `somfy-ble -t <mac> -p <pin>`).

### Auth succeeds but commands don't work

- Verify the PIN is correct (from the motor label, not the Zigbee install code)
- Use `identify` to test -- if the motor jogs, auth worked
- Some commands may not exist on your motor variant (e.g. `open`/`close` are
  venetian-only); use `services` to see what's available

### Motor moves but Zigbee still shows non-operational

- After setting limits via BLE, you may need to power-cycle the motor
- After changing `Application` or completing range calibration, the motor may leave the
  Zigbee network; enable permit-join and let it rejoin
- Remove and re-pair the device in zigbee2mqtt if the state doesn't update
- Read `configStatus` via MQTT to verify:
  ```bash
  mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \
    -m '{"read":{"cluster":258,"attributes":[7]}}'
  ```
  Value should have bit 0 set (odd number = operational)

### Tilt doesn't work on Venetian motor

- Check `config read motor` -- if Application is "Roller", change it:
  `config set motor Application Venetian` + `yes-config-write`
- Power-cycle the motor after changing the Application type
- Tilt may need separate limit calibration

## Zigbee Diagnostics (via zigbee2mqtt)

Useful MQTT commands for diagnosing the motor state alongside this tool:

```bash
# Read configStatus (attribute 7 on cluster 258 / WindowCovering)
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \
  -m '{"read":{"cluster":258,"attributes":[7]}}'

# configStatus bitmap:
#   bit 0: operational (1=yes, 0=NO -- this is your problem)
#   bit 1: online
#   bit 2: commands reversed
#   bit 3: lift closed-loop
#   bit 4: tilt closed-loop
#   bit 5: lift encoder
#   bit 6: tilt encoder

# Read windowCoveringMode (attribute 23)
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \
  -m '{"read":{"cluster":258,"attributes":[23]}}'

# Read windowCoveringType (attribute 0)
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \
  -m '{"read":{"cluster":258,"attributes":[0]}}'
# Type 0=Roller, 8=Tilt Blind Lift+Tilt (Venetian)

# Read basic info
mosquitto_pub -t 'zigbee2mqtt/DEVICE/set' \
  -m '{"read":{"cluster":"genBasic","attributes":["modelId","manufacturerName","swBuildId"]}}'
```

## Differences between the native tool and the ESP32 firmware

The command set is the same. Native-only extras:

| | Native `somfy-ble` | ESP32 firmware |
|---|---|---|
| `scan` | 10 s default, lists Somfy motors only (`scan all` for every device), shows the label MAC even on macOS | 5 s, lists all devices |
| `target` | MAC, scan #, platform address, or Zigbee EUI64 | MAC or scan # |
| `connect [target]` | optional target; auto-picks the only motor from the last scan; waits up to 30 s for the motor to advertise | needs `target` first |
| `config dump` | real hex dump, optional save to file | prints the manual commands |
| `config set` confirmation | `yes-config-write` must be the next command | any time later |
| Motor register | `--motors FILE`, `motors` and `save` commands | -- |
| Non-interactive use | `somfy-ble -t MAC -p PIN 'cmd; cmd'` | -- |
| History | persistent across sessions | last 16 commands, until reset |

