# NuPhy Air75 V3 (ANSI) — vendor HID configuration protocol

Statically reverse-engineered from the vendor WebHID configurator **NuPhyIO 2.0** (`https://drive.nuphy.io/`,
bundle `static/js/main.b3fb29e0.js` + lazy chunks). No device was touched while producing this document:
**nothing here has been verified on hardware.** The one exception is §16, added later: what the air75ctl
driver (`air75ctl/nuphy.py`) does and what static analysis of the firmware image showed.

The vendor files that the `file:line` references below point to (`ref/nuphyio/...`) were the author's local
working copies of the de-obfuscated web app. They are not part of this repository and are not distributed.

Confidence tags used on every claim:

- **[code]** — read directly from de-obfuscated vendor code. A reference is given as `file:line` inside
  `ref/nuphyio/` (e.g. `protocol_commands.js:248`) and/or a `main.js` character offset.
- **[emulator]** — taken from the behaviour or data of the vendor's built-in demo-mode firmware emulator
  (`ref/nuphyio/emulator.js`). The emulator is a dumb memory model; real firmware may differ.
- **[inferred]** — my interpretation. Treat as a hypothesis.
- **UNKNOWN** — not determinable from the bundle; what was searched is stated.

Byte values are hex unless a `d` suffix or plain context says decimal. "Packet" = one 64-byte HID report.

---

## 0. Summary

- The Air75 V3 is handled by the app's **"self-dev" / "mechanical" API** (class `Ln`, internally called
  `SelfDevKeyboardApi`, API type string `"NuPhy"`), selected because its feature object has `isMechanical: true`
  [code] (`api_factory.js:28-41`, `devices_features.js:1388`). Hall-effect models use a different class (`Pt`,
  API type `"GCome"`) with a different command set (§12).
- Firmware-side keycodes are **QMK-numbered 16-bit keycodes** (e.g. `MO(n)=0x5220|n`, `QK_KB_0=0x7E00`) [code]
  (`keycodes.js:1310-1380, 1698`). The firmware is not VIA-compatible; the transport is NuPhy's own.
- Transport: 64-byte output report (no report ID) → one 64-byte input report reply. Request magic `0x55`,
  reply magic `0xAA`, command id at byte 1, 8-bit additive checksum at byte 3, an 8-byte header, 56 bytes payload.
  Header fields 4..7 and the payload are XOR-obfuscated with a 1-byte session key that the host chooses and
  sends in the clear with command `0xEE` [code].
- Every "setting" is a **memory region addressed by (command, offset, length[, mode])**: `Get*` commands read
  `length` bytes at `offset`; `Set*` commands write them. There is no command sequence number and no paging
  other than the 16-bit offset.

---

## 1. Device identification

| Item | Value | Conf. |
|---|---|---|
| USB VID | `0x19F5` (6645d) | [code] `devices_features.js:399` |
| PID, normal ("app") mode | `0x1028` (4136d) → device type enum `Air75V3 = 10` | [code] `devices_features.js:396-402` |
| PID, bootloader ("Upgrader") | `0x0722` (1826d) | [code] `devices_features.js:668-674` |
| PID, 2.4G dongle "NuPhy U1 Dongle" | `0x2620` (9760d), dongle type `U1 = 0x100000`; dongle bootloader `0x1020` | [code] `devices_features.js:852-858`, public `keyBoardList`/`dongleList` JSON |
| Sibling models | Air75 V3 ISO app `0x102A` / boot `0x0724`; JIS app `0x1029` / boot `0x0723` | [code] |
| Config HID collection | usage page `0x0001`, usage `0x00` (the WebHID filter is `{vendorId, productId, usagePage:1, usage:0}`) | [code] `devices_features.js:396-402`, `emulator.js` fn `O` |
| Reports | `sendReport(0, Uint8Array(64))`; replies via `inputreport`, parsed as `new Uint8Array(e.data.buffer)` (64 bytes, no report id) | [code] `hid_transport.js:35, 171-200` |

The complete PID table for all models is in `ref/nuphyio/device_table.json` (not included).

---

## 2. Packet framing

### 2.1 Request (host → keyboard), 64 bytes  [code] `protocol_codec.js:110-141` (main.js ≈ 2022300..2022780, module 36937)

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 1 | magic | `0x55` (`WriteCommand`) |
| 1 | 1 | command id | see §4 |
| 2 | 1 | reserved | always `0x00` |
| 3 | 1 | checksum | `sum(bytes[4..63]) & 0xFF`, computed **after** XOR obfuscation |
| 4 | 1 | length | payload length for this packet, 0..56, **XOR key** |
| 5 | 1 | offset low | **XOR key** |
| 6 | 1 | offset high | **XOR key** |
| 7 | 1 | "handle" | extra selector, used as **mode index** by per-mode commands, else 0; **XOR key** |
| 8.. | ≤56 | payload | each payload byte **XOR key**; bytes after the payload stay `0x00` (not XORed) |

In words: the checksum is the low 8 bits of the sum of bytes 4..63; bytes 4..7 and the payload are XORed with the
session key before the checksum is computed. A Python version is in §2.6.

There is **no CRC**, no sequence number, no fragment counter. Multi-packet transfers are just successive requests
with increasing `offset` (§2.5).

### 2.2 Session key ("secret key") — command `0xEE`  [code] `protocol_codec.js:143-149`, `protocol_commands.js:647`

The first thing the app does after opening the device is send `SetSecretKey`:

| Offset | Value |
|---|---|
| 0 | `0x55` |
| 1 | `0xEE` |
| 2 | `0x00` |
| 3 | checksum = `sum(bytes[4..63]) & 0xFF` |
| 4 | the JS global `length` (= `window.length`, the number of sub-frames; **0** in the normal app) — almost certainly a vendor bug, so effectively `0x00` |
| 5..7 | `0x00` |
| 8..63 | 56 bytes from `crypto.getRandomValues`, sent **in the clear** (this packet is never XORed) |

Session key = `random[20]` i.e. **packet byte 28**; if that byte is 0 the host uses `0xAA` instead
(`this.secretKey = t[20] || 170`). The host then XORs all later traffic with that key.

- [emulator] the virtual firmware does `secretKey = packet[28]` and replies with the same packet with byte 0
  changed to `0xAA` (`emulator.js:519-535`). It does **not** implement the `|| 0xAA` fallback, so what real
  firmware does when byte 28 is `0x00` is **UNKNOWN** — a driver should simply never send 0 there.
- [emulator] before any `0xEE` the emulator's key is 0, i.e. traffic is plain. Whether real firmware answers
  un-keyed (key = 0) requests without a prior `0xEE` is **UNKNOWN** (see §14).
- [inferred] a driver may send `0xEE` with a payload whose byte 20 is any fixed non-zero value (the other 55
  random bytes are not used by the host; whether the firmware uses them is UNKNOWN).
- The key is per HID session in the app (a new one on every page load). Whether the keyboard keeps the key across
  USB re-enumeration/sleep is UNKNOWN.

### 2.3 Response (keyboard → host), 64 bytes

What the host actually relies on [code]:

| Offset | Field | Host behaviour |
|---|---|---|
| 0 | magic `0xAA` (`ReadCommand`) | reports with byte0 ≠ `0xAA` are routed to the unsolicited-report handler once it is installed (`hid_transport.js:35-41`) |
| 1 | command id echo | the **only** validity check: `resp[1] === req[1]`, otherwise "Command response mismatch" → retry (`hid_transport.js:296-298`) |
| 8..8+len | payload, XOR key | read replies: `data = xor(resp[8 .. 8+len])` (`protocol_commands.js:196-246`) |

Everything else in the reply is ignored by the app (it never checks the reply checksum, length, offset or any
status byte). **There are no success/error status codes in this protocol as far as the app is concerned**: a write
"succeeded" if any reply with the same command id arrived in time. Firmware-side error signalling is UNKNOWN.

[emulator] reply layout produced by the virtual firmware (`emulator.js:537-565`):

- read command: `[0xAA, cmd, req[2], cs, len^k, offLo^k, offHi^k, handle^k, data^k ...]` with `cs` recomputed as
  `sum(bytes[4..]) & 0xFF`;
- write command: the request echoed back with byte 0 = `0xAA` (same checksum byte as the request).

### 2.4 Unsolicited reports (keyboard → host)  [code] `protocol_commands.js:100-134`, `protocol_codec.js:70-77`

Byte 0 is the report id (never `0xAA`). **Not XORed** (the app reads them raw).

| Byte 0 | Name | Layout | Trigger |
|---|---|---|---|
| `0xA2` | ModeStateChange | `[1]` = current Fn layer, `[2]` = current mode (0 = Mac, 1 = Win) | layer / mode switch change (`:372`) |
| `0xD7` | LightStateChange | `[1..]` = light state block, same layout as §7.1 (17 or 22 bytes) | light changed from the keyboard (`:384`) |
| `0xF4` | SleepCfgChange | `[1]` = sleep enable, `[2]` = sleep time, `[3]` = deep-sleep time | (`:393`) |
| `0xF2` | KeyboardReset | no payload used | keyboard was factory-reset (also sent ≈200 ms after `0xF1` [emulator]) |
| `0xC1` | KeyUpload | `[1]` = matrix row, `[2]` = matrix col, `[3]` = 1 pressed / else released | only after `SetKeyUpload(1)` (`:310`) |
| `0xFE` | LogUpload | `[1]` = fragment count, `[2]` = fragment index, `[3..]` = UTF-8 text | only after `SetDebugLog(1)` (main.js module 65200, `T` handler) |

Note `0xC1` and `0xFE` are also command ids; the difference is byte 0 being the id itself rather than `0xAA`.
There is **no battery, charging, or connection-mode report** handled for this API class (see §10).

### 2.5 Chunking, timeouts, retries, handshake  [code]

- Max payload per packet: **56 bytes** (`Bt = 56`, `selfdev_helpers.js`). Reads of `n` bytes are split into
  `ceil(n/56)` requests with `offset += 56`; writes likewise. One exception: `GetKeyLightColor (0xD2)` uses
  chunks of **54** (a multiple of 3) (`protocol_commands.js:1712`).
- A zero-length write (`len = 0`, no payload) is sent exactly once (used by reset commands) (`:248-308`).
- The app runs a strict FIFO queue: one request in flight, next is sent only after reply/timeout
  (`hid_transport.js:300-360`).
- Write timeout 2000 ms. Read (reply) timeout: `retryDelay` = **1000 ms** for this API (`setRetryDelay(1e3)`,
  `protocol_commands.js:169`; default for other classes is 200 ms).
- Retries: `maxRetries = 3` → up to **4 attempts** per request, immediately re-sent on timeout or on command-id
  mismatch; buffers are flushed between attempts (`hid_transport.js:364-410`).
- No keep-alive / heartbeat. No "enter/exit config mode". No explicit "save/commit" command exists in the code;
  persistence of writes is therefore presumably immediate [inferred] — UNKNOWN on hardware.
- Initialisation sequence performed by the app (`init`, `protocol_commands.js:406-452`), all reads except the first:
  1. `0xEE` SetSecretKey
  2. `0xFA` GetAppDefineSize (len 10)
  3. `0xFB` GetAppDefine: mode names (offset 0 and 56, len 56). Mode 0 is tried up to 3× with 500 ms pauses until
     it decodes as valid UTF-8.
  4. `0xA0` GetBase (len 8)
  5. `0xB1` GetDefaultKeys, offset `4*keysDataSize`, len `keysDataSize` (default layer 4, used to build the
     matrix-index ↔ key-position map, §9.2)
  6. installs the unsolicited-report handler
  7. `0xC2` GetMacro for mode 0 and 1 (2048 bytes each)
  8. `0xB5` GetSOCD (256), `0xB8` GetTapDance (512), `0xBB` GetTGL (128)

  None of these is a protocol requirement other than (probably) step 1 [inferred].

### 2.6 Minimal reference implementation (derived, not vendor code)

```python
def packet(cmd, length, offset=0, data=b"", handle=0, key=0):
    p = bytearray(64)
    p[0], p[1], p[2] = 0x55, cmd, 0
    p[4] = length ^ key
    p[5] = (offset & 0xFF) ^ key
    p[6] = ((offset >> 8) & 0xFF) ^ key
    p[7] = handle ^ key
    for i, b in enumerate(data): p[8 + i] = b ^ key
    p[3] = sum(p[4:]) & 0xFF
    return bytes(p)

def set_key_packet(rnd56):            # rnd56[20] must be non-zero; key = rnd56[20]
    p = bytearray(64); p[0], p[1] = 0x55, 0xEE; p[8:] = rnd56; p[3] = sum(p[4:]) & 0xFF
    return bytes(p)

def reply_payload(resp, length, key): # caller must have checked resp[0]==0xAA and resp[1]==cmd
    return bytes(b ^ key for b in resp[8:8 + length])
```

Worked examples (computed with the above):

- GetBase, key 0: `55 A0 00 08 08 00 00 00` + 56×`00`.
- GetBase, key `AA`: `55 A0 00 A0 A2 AA AA AA` + 56×`00` (checksum `A2+AA+AA+AA = 2A0 → A0`).
- SetUseKeys, key 0, layer 4, matrix index 48 (Caps Lock) := `KC_LCTL (0x00E0)`; `keysDataSize = 196`,
  offset `= 4*196 + 2*48 = 880 = 0x0370`: `55 B3 00 55 02 70 03 00 00 E0` + zeros.

---

## 3. Addressing model and geometry

`GetBase (0xA0)`, offset 0, len 8 → 8 bytes [code] `protocol_commands.js:832-874`:

| Byte | Meaning | Demo value [emulator] |
|---|---|---|
| 0 | `currentMode` (0 = "Mac", 1 = "Windows"; order from `modeNames`) | 0 |
| 1 | `layerCount` (total layers across modes) | 8 |
| 2 | `layersPerMode` | 4 |
| 3 | `matrixRow` | 6 |
| 4 | `matrixCol` | 16 (decimal) |
| 5 | extra-key byte `b5`: if `b5 & 0x80` then `extra = b5 & 0x7F` else `extra = 2`. (The code first replaces `b5` by 0 if `b5 ^ key == 0`.) | 0 → extra = 2 |
| 6, 7 | not used by the app — UNKNOWN | 0, 0 |

Derived [code]:

- `keysDataSize = 2*matrixRow*matrixCol + 2*extra` bytes per layer = `2*96 + 4 =` **196** for the demo image.
  Each layer is `matrixRow*matrixCol` 2-byte keycodes in row-major order followed by `extra` 2-byte entries. On
  the Air75 V3 the two extra entries are the **knob rotation** actions (index 96 = CCW, 97 = CW) [emulator+inferred
  from the layout match in §9.2].
- Number of modes = `layerCount / layersPerMode` = 2. Absolute layer `L` belongs to mode `floor(L/4)` (`Kn`).
  Mode 0 (Mac) = layers 0..3, mode 1 (Windows) = layers 4..7; within a mode: base, Fn layer 1, 2, 3.
- Valid `mode` (the header "handle" byte) values: 0, 1 (`validateMode`, `:190`).

---

## 4. Command table (self-dev API — applies to Air75 V3)

Enum source: [code] `protocol_codec.js:26-66` (module 40877, main.js 1935525..1938965). "R" = read (payload in reply),
"W" = write (payload in request). `mode` = header byte 7. All offsets/lengths are in the header (§2.1).
Line numbers refer to `ref/nuphyio/protocol_commands.js` unless stated.

| Id | Name | Dir | Offset / len / mode | Payload | Used for | Conf. |
|---|---|---|---|---|---|---|
| `2F` | GetDongelName | R | 0 / 20 / – | `[0]==1` → no paired name; else ASCII from byte 1 | **dongle only**: paired keyboard name | [code] `firmware_update_DANGEROUS.js:1554` |
| `A0` | GetBase | R | 0 / 8 / – | §3 | geometry, current mode | [code] :832 |
| `A1` | GetFirmwareInfo | R | 0 / 8 / – | §5 | firmware version | [code] :137-160 |
| `B1` | GetDefaultKeys | R | `L*keysDataSize + 2*idx` / any / – | 2-byte BE keycodes | factory keymap (all 8 layers) | [code] :703, :2113 |
| `B2` | GetUseKeys | R | same addressing | 2-byte BE keycodes | current keymap | [code] :788, :2131 |
| `B3` | SetUseKeys | W | same addressing, len 2 per key (or a whole mode: 4*keysDataSize bytes, chunked) / mode byte 0 | 2-byte BE keycodes | remap a key; import | [code] :2149 |
| `B4` | RestoreUseLayers | W | offset = **first layer index**, len = **number of layers**, payload = that many `00` bytes | zeros | restore layer(s) to default | [code] :2340 |
| `B5` | GetSOCD | R | `mode*128 + 4*id` / (init: 0 / 256) | 4-byte SOCD records (§6.3) | SOCD table | [code] :479 |
| `B6` | SetSOCD | W | `mode*128 + 4*id` / 4 or 8 | SOCD record(s) | SOCD | [code] :2617 |
| `B7` | ResetSOCD | W | 0 / 0 | none | clear all SOCD data | [code] :1887 |
| `B8` | GetTapDance | R | `mode*256 + 8*(id-64)` / (init: 0 / 512) | 8-byte tap-dance records (§6.4) | tap dance table | [code] :506 |
| `B9` | SetTapDance | W | `mode*256 + 8*(id-64)` / 8 | record | tap dance | [code] :2771 |
| `BA` | ResetTapDance | W | 0 / 0 | none | clear all tap dance | [code] :1887 |
| `BB` | GetTGL | R | `mode*64 + 2*(id-128)` / (init: 0 / 128) | 2-byte keycodes (§6.5) | toggle-key table | [code] :533 |
| `BC` | SetTGL | W | `mode*64 + 2*(id-128)` / 2 | keycode | toggle key | [code] :2411 |
| `BD` | ResetTGL | W? | — | — | defined in the enum, **never sent** by the app. Layout UNKNOWN | [code] enum only |
| `C1` | SetKeyUpload | W | 0 / 1 | `01` start / `00` stop | key-event reporting (`0xC1` reports) for macro recording | [code] :3495 |
| `C2` | GetMacro | R | `mode*2048 + addr` / (init: 2048 per mode) | macro area (§8) | macros | [code] :3153 |
| `C3` | SetMacro | W | `mode*2048 + addr` / n | macro area bytes | macros | [code] :3071 |
| `D1` | GetLightCount | R? | — | — | enum only, never sent. UNKNOWN | [code] enum only |
| `D2` | GetKeyLightColor | R | `3*led` / total `3*(84+20)=312`, **chunk 54** | RGB triplets per LED index | live per-LED colour preview | [code] :1712 |
| `D5` | GetLightState | R | 0 / 17 (fw < 1.0.17.6) or 22 / **mode** | §7.1 | backlight + side light state | [code] :1045 |
| `D6` | SetLightState | W | field offset within the block / field len / **mode** | raw bytes | set any light parameter | [code] :1093 |
| `D8` | SetSignalColor | W | byte offset in the tuple stream (0, 56, …) / 4·n ≤ 56 / **mode** | n × `[ledIndex, R, G, B]` | per-key custom colours (mode 21) | [code] :1207 |
| `E1` | GetKeyboardFunc | R | 0 / 4 / **mode** | §10.1 | debounce + Win-lock flags | [code] :1812 |
| `E2` | SetKeyboardFunc | W | byte index 0..3 / 1 (or 0 / 4) / **mode** | §10.1 | same | [code] :974, :1444-1700 |
| `E3` | SetDebounceTime | W? | — | — | enum only, never sent. UNKNOWN | [code] enum only |
| `E4` | TestDelayTime | ? | — | — | enum only, never sent. UNKNOWN | [code] enum only |
| `E5` | SetTouchBarConfig | W | field offset 0..5 / 1 | §10.4 | touch bar — **Node series only**, not Air75 V3 | [code] :1303 |
| `E6` | GetTouchBarConfig | R | 0 / 10 | §10.4 | same | [code] :1369 |
| `EE` | SetSecretKey | W | special (§2.2) | 56 random bytes | session XOR key | [code] |
| `EF` | SetIapMode | W | 0 / 0 | none | **DANGEROUS — reboot into bootloader** (§13) | [code] :1412 |
| `F1` | RestoreFactory | W | 0 / 0 | none | **factory reset of everything** (§11) | [code] :1887 |
| `F3` | GetSleepInfo | R | 0 / 4 | §10.2 | sleep settings | [code] :1602, :1812 |
| `F5` | SetSleepCfg | W | 0 / 1, 3 or 4 | §10.2 | sleep settings | [code] :1570-1668 |
| `FA` | GetAppDefineSize | R | 0 / 10 | `size = (b0<<8) | b1` (big-endian) | size of host-defined blob | [code] :454 |
| `FB` | GetAppDefine | R | offset / len | §10.3 | mode names, reminder string, accessory type | [code] :2916 |
| `FC` | SetAppDefine | W | offset / len | §10.3 | same | [code] :2940 |
| `FD` | GetDebugEnable | R? | — | — | enum only, never sent. UNKNOWN | [code] enum only |
| `FE` | SetDebugLog | W | 0 / 1 | `01` on / `00` off | firmware debug log stream (`0xFE` reports) | [code] :615 |

Unsolicited report ids: §2.4. Ids not listed (e.g. `C0`, `D0`, `D3`, `D4`, `D7` as a command, `E0`, `F0`, `F2`, `F4`
as commands) do not appear anywhere in the bundle — UNKNOWN whether the firmware implements them.

[emulator] the virtual firmware classifies as *read* only: `A0 A1 B1 B2 B5 C2 D1 D2 D5 E1 F3 FA FB FD`; every
other id is treated as a write into a memory image keyed by that id, and `F1` additionally emits a `0xF2` report
after 200 ms (`emulator.js:410-535`). (`B8`, `BB`, `E6` are missing from its read set — an emulator bug, not a
protocol fact.) The emulator has backing memory for `D1`, `FD`, `2F`, `E3`, `E4`, `BD` = *undefined*, so it gives
no information about them.

---

## 5. Device info

### 5.1 Firmware version — `A1`, 8 bytes  [code] `protocol_codec.js:188-200`

`version = "{b2}.{b1}.{b0}"`, and if `b3 == 0xAA`: `+ ".{b4 | b5<<8}"`.
[emulator] demo image `12 00 01 AA 07 00 00 00` → `"1.0.18.7"`.
Bytes 6..7: UNKNOWN. Feature gating compares these dotted strings (§9.4).

### 5.2 Battery / connection mode / paired host — not available

The self-dev API class has no battery, charge, wireless-state or BT-slot query, and handles no such report
[code] (searched: `BatteryStateReport`, `WirelessStateChange`, `DongleConnectionReport (0xFA)` are only parsed in
the Hall-effect class `Pt`, `module_86736_full.js`; the UI's `isSupportBatteryShow` is true only for model WH80).
→ **UNKNOWN / not exposed** for Air75 V3. The only related controls are keycodes (`NP_BAT_SHOW`, `NP_LNK_*`, §6.2).

### 5.3 Current mode / layer

`GetBase[0]` = current mode; live changes arrive as report `0xA2` (`[1]` Fn layer, `[2]` mode) [code]. The OS mode
(Mac/Win) is **read-only** from the host side: no command sets it (it follows the hardware switch) [inferred from
absence].

---

## 6. Keymap

### 6.1 Storage and commands  [code] `protocol_commands.js:703-790, 2076-2240`

- Keymap memory = `layerCount` × `keysDataSize` bytes; entry `idx` of absolute layer `L` is at byte offset
  `L*keysDataSize + 2*idx`, 2 bytes **big-endian** (`[code>>8, code&0xFF]`, `splitToBytes` :2765).
- Read current: `B2`; read factory default: `B1`; write: `B3` (header mode byte = 0).
- The app's `setKey(layer, idx, bytes)`: reads the current 2 bytes (`B2`); if equal → no-op; if the old value is an
  advanced key (`7F xx`) it forgets that id locally; then writes the 2 bytes with `B3`. "Restore key" writes the
  2 bytes read from `B1` (there is no single-key restore command).
- Restore whole layers: `B4` with offset = first layer, len = count, payload = `count` zero bytes. The app calls it
  for one layer, or for the 4 layers of a mode (`offset = 4*mode, len = 4`).
- [code] The app only ever *writes* keycodes it can represent (§6.2), but the firmware keycode space is plain QMK.
  Whether the firmware honours QMK codes the app never sends (e.g. `LT()`, `MT()`, `TG()`, `QK_MODS`) is UNKNOWN.

### 6.2 Keycode encoding (16-bit, QMK numbering)  [code] `keycodes.js:23-1300 (enum l), 1310-1380 (ranges), 1698-1787 (NuPhy), 1791-1945 (map)`, `protocol_codec.js:161-186`

| Range | Meaning | App support |
|---|---|---|
| `0x0000` | `KC_NO` | yes |
| `0x0001` | `KC_TRANSPARENT` (fall through to lower layer) | read: shown as empty (maps to app `KC_NO`) |
| `0x0004..0x00A4` | basic HID keyboard usages (`KC_A=04` … `KC_EXSEL=A4`), written unchanged | yes (`IS_BASIC_KEYCODE`) |
| `0x00A5..0x00A7` | system power / sleep / wake | not in the app map |
| `0x00A8..0x00C2` | consumer/media (table below) | subset |
| `0x00CD..0x00DF` | mouse keys: `CD..D0` move U/D/L/R, `D1..D8` buttons 1..8, `D9..DC` wheel U/D/L/R, `DD..DF` accel | buttons 1-5 + wheel only |
| `0x00E0..0x00E7` | modifiers LCtrl, LShift, LAlt, LGui, RCtrl, RShift, RAlt, RGui | yes (`IS_MODIFIER_KEYCODE`) |
| `0x5220 \| n` | `MO(n)` momentary layer, n = 0..31 (absolute layer index) — app's `KC_FN0+n` | yes |
| `0x7700 \| id` | macro `id` 0..31 (high byte `0x77`) | yes (§8) |
| `0x7820..0x7834` | QMK RGB keycodes (`RGB_TOG=7820, RGB_MOD=7821, RGB_RMOD=7822, RGB_HUI=7823, RGB_HUD=7824, RGB_SAI=7825, RGB_SAD=7826, RGB_VAI=7827, RGB_VAD=7828, RGB_SPI=7829, RGB_SPD=782A`) | subset (table below) |
| `0x7C59` | `QK_LOCK` → app "keyboard lock" | yes |
| `0x7E00..0x7E57` | NuPhy custom keycodes (`QK_KB_0…`) | most |
| `0x7F00 \| id` | advanced key (high byte `0x7F`): id `00..3F` SOCD, `40..7F` Tap Dance, `80..BF` Toggle (TGL) | yes (§6.3-6.5) |

Full QMK enum as embedded in the bundle (1274 names) and the app-side enum: `ref/nuphyio/keycodes.json` (not included). The names this tool uses are in `air75ctl/data/nuphy_air75v3.json`.
The app's key-type classifier is `checkKeyDataType` (`protocol_codec.js:204`): high byte `0x77` → Macro, high byte
`0x7F` → advanced by id range.

**NuPhy custom keycodes** (`QK_KB_0 = 0x7E00`, consecutive) [code] `keycodes.js:1698-1787`:

| code | name | | code | name | | code | name |
|---|---|---|---|---|---|---|---|
| 0x7E00 | RF_DFU | | 0x7E1E | LOCK_WIN | | 0x7E3C | TOG_SIDE_LED |
| 0x7E01 | LNK_USB | | 0x7E1F | RGB_DIR_LEFT | | 0x7E3D | FN_REVERSE |
| 0x7E02 | LNK_RF | | 0x7E20 | RGB_DEI_RIGHT | | 0x7E3E | SIDE_SWITCH |
| 0x7E03 | LNK_BLE1 | | 0x7E21 | RGB_DIR_TOGGLE | | 0x7E3F | MAC_SRT |
| 0x7E04 | LNK_BLE2 | | 0x7E22 | BLE_TEST_START | | 0x7E40 | WIN_LOCK_SCREEN |
| 0x7E05 | LNK_BLE3 | | 0x7E23 | BLE_TEST_STOP | | 0x7E41 | MAC_LOCK_SCREEN |
| 0x7E06 | MAC_TASK | | 0x7E24 | LOW_SLEEP_TEST | | 0x7E42 | MAC_FINDER_SEARCH |
| 0x7E07 | MAC_SEARCH | | 0x7E25 | DEEP_SLEEP_TEST | | 0x7E43 | MAC_FORCE_QUIT |
| 0x7E08 | MAC_VOICE | | 0x7E26 | SIDE_TEST | | 0x7E44 | MAC_KC_EMOJI |
| 0x7E09 | MAC_CONSOLE | | 0x7E27 | DEBUG_STATUS | | 0x7E45 | WIN_BACK_2_DESKTOP |
| 0x7E0A | MAC_PRT | | 0x7E28 | PS_SHOW_OR_HIDE_RULERS | | 0x7E46 | WIN_TASK_MANAGER |
| 0x7E0B | MAC_PRTA | | 0x7E29 | PS_NEW_DUPLICATE_LAYER | | 0x7E47 | TOUCH_SWITCH |
| 0x7E0C | MAC_GLOBOL | | 0x7E2A | PS_MERGE_LAYERS | | 0x7E48 | WIN_SWITCH_DESKTOPS_LEFT |
| 0x7E0D | SIDE_VAI | | 0x7E2B | PS_FILL | | 0x7E49 | WIN_SWITCH_DESKTOPS_RIGHT |
| 0x7E0E | SIDE_VAD | | 0x7E2C | PS_LEVELS_ADJUSTMENT | | 0x7E4A | MAC_SWITCH_DESKTOPS_LEFT |
| 0x7E0F | SIDE_MOD | | 0x7E2D | PS_ZOOM_IN | | 0x7E4B | MAC_SWITCH_DESKTOPS_RIGHT |
| 0x7E10 | SIDE_HUI | | 0x7E2E | PS_ZOOM_OUT | | 0x7E4C | WIN_TOUCH_PGM_LEFT |
| 0x7E11 | SIDE_SPI | | 0x7E2F | AI_SAVE_FOR_WEB | | 0x7E4D | WIN_TOUCH_PGM_RIGHT |
| 0x7E12 | SIDE_SPD | | 0x7E30 | AI_UNDO | | 0x7E4E | MAC_TOUCH_PGM_LEFT |
| 0x7E13 | DEV_RESET | | 0x7E31 | AI_SHOW_OR_HIDE_GUIDES | | 0x7E4F | MAC_TOUCH_PGM_RIGHT |
| 0x7E14 | SLEEP | | 0x7E32 | AI_ZOOM_IN | | 0x7E50 | CTRL_CENTER |
| 0x7E15 | BAT_SHOW | | 0x7E33 | AI_ZOOM_OUT | | 0x7E51 | WINDOW_WELT_LEFT |
| 0x7E16 | MAC_DND | | 0x7E34 | FIGMA_SHOW_OR_HIDE_UI | | 0x7E52 | WINDOW_WELT_RIGHT |
| 0x7E17 | BAT_NUM | | 0x7E35 | FIGMA_PIXEL_GRID | | 0x7E53 | MAC_SHOW_DESKTOP |
| 0x7E18 | TOGGLE_RGB_SW | | 0x7E36 | FIGMA_ALIGN_LEFT | | 0x7E54 | MAC_LINGO_SWITCH |
| 0x7E19 | RGB_TEST | | 0x7E37 | FIGMA_FLATTEN_SELECTION | | 0x7E55 | WIN_DICTATE |
| 0x7E1A | TOOGLE_DIRECTION | | 0x7E38 | FIGMA_STRIKETHROUGH | | 0x7E56 | FLEXO1 |
| 0x7E1B | LOOP_HUE | | 0x7E39 | FIGMA_ZOOM_IN | | 0x7E57 | WIN_REPORT_REVERSE |
| 0x7E1C | LOOP_LIGHT | | 0x7E3A | FIGMA_ZOOM_OUT | | | |
| 0x7E1D | LOOP_SPEED | | 0x7E3B | TOG_CAP_IND | | | |

Names are the vendor's (typos included). Meaning is by name only [inferred]; notable ones: `LNK_USB/RF/BLE1-3` =
switch connection target; `SIDE_*` = side-light brightness/mode/hue/speed; `DEV_RESET` = keyboard reset key;
`RF_DFU` = **2.4G module DFU (dangerous, §13)**; `SLEEP` = toggle auto sleep; `BAT_SHOW` = show battery on LEDs;
`TOG_CAP_IND`, `TOG_SIDE_LED`; `FN_REVERSE` (fw ≥ 1.0.5.6) = swap F-row/media; `LOCK_WIN`; `TOUCH_SWITCH`,
`*_TOUCH_PGM_*` relate to Node-series touch bars.

**Every non-basic firmware code the app can read/write** (anything else read from the device is displayed as
"none"; anything else cannot be assigned from the UI) [code] `keycodes.js:1791-1945`:

| fw code | firmware name | app (UI) name |
|---|---|---|
| 0x00AF | KC_MEDIA_SELECT | KC_MEDIA_PLAYER |
| 0x00A9 | KC_AUDIO_VOL_UP | KC_VOL_UP |
| 0x00AA | KC_AUDIO_VOL_DOWN | KC_VOL_DOWN |
| 0x00A8 | KC_AUDIO_MUTE | KC_MUTE |
| 0x00AE | KC_MEDIA_PLAY_PAUSE | KC_PLAY |
| 0x00AD | KC_MEDIA_STOP | KC_MEDIA_STOP |
| 0x00AC | KC_MEDIA_PREV_TRACK | KC_MEDIA_PREV |
| 0x00AB | KC_MEDIA_NEXT_TRACK | KC_MEDIA_NEXT |
| 0x00BD | KC_BRIGHTNESS_UP | KC_SCRN_BRIGHTNESS_UP |
| 0x00BE | KC_BRIGHTNESS_DOWN | KC_SCRN_BRIGHTNESS_DOWN |
| 0x00B5 | KC_WWW_HOME | KC_WWW_HOME |
| 0x00B9 | KC_WWW_REFRESH | KC_WWW_REFRESH |
| 0x00B8 | KC_WWW_STOP | KC_WWW_STOP |
| 0x00B6 | KC_WWW_BACK | KC_WWW_BACK |
| 0x00B7 | KC_WWW_FORWARD | KC_WWW_FORWARD |
| 0x00BA | KC_WWW_FAVORITES | KC_WWW_FAVORITES |
| 0x00B4 | KC_WWW_SEARCH | KC_WWW_SEARCH |
| 0x00B3 | KC_MY_COMPUTER | KC_MY_COMPUTER |
| 0x00B2 | KC_CALCULATOR | KC_CALCULATOR |
| 0x0077 | KC_SELECT | KC_SELECT |
| 0x00B0 | KC_MEDIA_EJECT | KC_MEDIA_EJECT |
| 0x00BB | KC_MEDIA_FAST_FORWARD | KC_NO |
| 0x00BC | KC_MEDIA_REWIND | KC_NO |
| 0x00BF | KC_CONTROL_PANEL | KC_NO |
| 0x00C0 | KC_ASSISTANT | KC_NO |
| 0x00B1 | KC_MAIL | KC_MAIL |
| 0x7822 | RGB_MODE_REVERSE | KC_FN_NEXT_LIGHT |
| 0x7821 | RGB_MODE_FORWARD | KC_FN_PRE_LIGHT |
| 0x7821 | RGB_MODE_FORWARD | KC_FN_LIGHT_TOGGLE |
| 0x7E19 | NP_RGB_TEST | KC_FN_LIGHT_TEST |
| 0x7828 | RGB_VAD | KC_FN_LIGHT_DOWN |
| 0x7827 | RGB_VAI | KC_FN_LIGHT_UP |
| 0x7E1C | NP_LOOP_LIGHT | KC_FN_LIGHT_LOOP |
| 0x7E18 | NP_TOGGLE_RGB_SW | KC_FN_LIGHT_OFF |
| 0x782A | RGB_SPD | KC_FN_SPEED_SLOWLY |
| 0x7829 | RGB_SPI | KC_FN_SPEED_FAST |
| 0x7E1D | NP_LOOP_SPEED | KC_FN_SPEED_LOOP |
| 0x7E1F | NP_RGB_DIR_LEFT | KC_FN_LIGHT_LEFT |
| 0x7E20 | NP_RGB_DEI_RIGHT | KC_FN_LIGHT_RIGHT |
| 0x7E21 | NP_RGB_DIR_TOGGLE | KC_FN_TREND |
| 0x7823 | RGB_HUI | KC_FN_COLOR_DOWN |
| 0x7824 | RGB_HUD | KC_FN_COLOR_UP |
| 0x7E1B | NP_LOOP_HUE | KC_FN_COLOR_LOOP |
| 0x7E0D | NP_SIDE_VAI | KC_FN_SIDE_LIGHT_UP |
| 0x7E0E | NP_SIDE_VAD | KC_FN_SIDE_LIGHT_DOWN |
| 0x7E12 | NP_SIDE_SPD | KC_FN_SIDE_SLOWLY |
| 0x7E11 | NP_SIDE_SPI | KC_FN_SIDE_FAST |
| 0x7E10 | NP_SIDE_HUI | KC_FN_SIDE_COLOR_LOOP |
| 0x7E0F | NP_SIDE_MOD | KC_FN_SIDE_MODE_LOOP |
| 0x00D1 | KC_MS_BTN1 | KC_MS_LEFT_BTN |
| 0x00D3 | KC_MS_BTN3 | KC_MS_MIDDLE_BTN |
| 0x00D2 | KC_MS_BTN2 | KC_MS_RIGHT_BTN |
| 0x00D5 | KC_MS_BTN5 | KC_MS_GO_AHEAD |
| 0x00D4 | KC_MS_BTN4 | KC_MS_GO_BACK |
| 0x00D9 | KC_MS_WH_UP | KC_MS_WH_UP |
| 0x00DA | KC_MS_WH_DOWN | KC_MS_WH_DOWN |
| 0x00DB | KC_MS_WH_LEFT | KC_MS_WH_LEFT |
| 0x00DC | KC_MS_WH_RIGHT | KC_MS_WH_RIGHT |
| 0x0032 | KC_NONUS_HASH | KC_NONUS_HASH |
| 0x0064 | KC_NONUS_BACKSLASH | KC_NONUS_BACKSLASH |
| 0x0087 | KC_INTERNATIONAL_1 | KC_INTERNATIONAL_1 |
| 0x0089 | KC_INTERNATIONAL_3 | KC_INTERNATIONAL_3 |
| 0x7E13 | NP_DEV_RESET | KC_FN_RESET |
| 0x008B | KC_INTERNATIONAL_5 | KC_INTERNATIONAL_5 |
| 0x0091 | KC_LANGUAGE_2 | KC_LANGUAGE_2 |
| 0x0090 | KC_LANGUAGE_1 | KC_LANGUAGE_1 |
| 0x0093 | KC_LANGUAGE_4 | KC_INTERNATIONAL_4 |
| 0x0088 | KC_INTERNATIONAL_2 | KC_INTERNATIONAL_2 |
| 0x7C59 | QK_LOCK | KC_FN_KEYBOARD_LOCK |
| 0x7E1E | NP_LOCK_WIN | KC_FN_WIN_KEY_LOCK |
| 0x7E00 | NP_RF_DFU | KC_FN_BOOT |
| 0x0068 | KC_F13 | KC_F13 |
| 0x0069 | KC_F14 | KC_F14 |
| 0x006A | KC_F15 | KC_F15 |
| 0x006B | KC_F16 | KC_F16 |
| 0x006C | KC_F17 | KC_F17 |
| 0x006D | KC_F18 | KC_F18 |
| 0x006E | KC_F19 | KC_F19 |
| 0x006F | KC_F20 | KC_F20 |
| 0x0070 | KC_F21 | KC_F21 |
| 0x0071 | KC_F22 | KC_F22 |
| 0x0072 | KC_F23 | KC_F23 |
| 0x0073 | KC_F24 | KC_F24 |
| 0x7E06 | NP_MAC_TASK | KC_MAC_MISSION_CONTROL |
| 0x7E09 | NP_MAC_CONSOLE | KC_MAC_LAUNCHPAD |
| 0x7E08 | NP_MAC_VOICE | KC_MAC_SIRI |
| 0x7E07 | NP_MAC_SEARCH | KC_FN_MAC_SEARCH |
| 0x7E16 | NP_MAC_DND | KC_SYS_MAC_DND |
| 0x7E01 | NP_LNK_USB | KC_FN_CONNECT_MODE_USB |
| 0x7E02 | NP_LNK_RF | KC_FN_CONNECT_MODE_RF24G |
| 0x7E03 | NP_LNK_BLE1 | KC_FN_CONNECT_MODE_BLE1 |
| 0x7E04 | NP_LNK_BLE2 | KC_FN_CONNECT_MODE_BLE2 |
| 0x7E05 | NP_LNK_BLE3 | KC_FN_CONNECT_MODE_BLE3 |
| 0x0046 | KC_PRINT_SCREEN | KC_PRINT_SCREEN |
| 0x7E0A | NP_MAC_PRT | KC_FN_WIN_GLOBAL_SCREENSHOT |
| 0x7E0B | NP_MAC_PRTA | KC_FN_WIN_AREA_SCREENSHOT |
| 0x7E0A | NP_MAC_PRT | KC_FN_MAC_GLOBAL_SCREENSHOT |
| 0x7E0B | NP_MAC_PRTA | KC_FN_MAC_AREA_SCREENSHOT |
| 0x7E0C | NP_MAC_GLOBOL | FN_KC_MAC_GLOBOL |
| 0x7E14 | NP_SLEEP | KC_FN_SLEEP_SWITCH |
| 0x7E15 | NP_BAT_SHOW | KC_FN_BATTERY_SHOW |
| 0x7E27 | NP_DEBUG_STATUS | KC_FN_DEBUG_STATUS |
| 0x7E28 | NP_PS_SHOW_OR_HIDE_RULERS | KC_FN_PS_SHOW_OR_HIDE_RULERS |
| 0x7E29 | NP_PS_NEW_DUPLICATE_LAYER | KC_FN_PS_NEW_DUPLICATE_LAYER |
| 0x7E2A | NP_PS_MERGE_LAYERS | KC_FN_PS_MERGE_LAYERS |
| 0x7E2B | NP_PS_FILL | KC_FN_PS_FILL |
| 0x7E2C | NP_PS_LEVELS_ADJUSTMENT | KC_FN_PS_LEVELS_ADJUSTMENT |
| 0x7E2D | NP_PS_ZOOM_IN | KC_FN_PS_ZOOM_IN |
| 0x7E2E | NP_PS_ZOOM_OUT | KC_FN_PS_ZOOM_OUT |
| 0x7E2F | NP_AI_SAVE_FOR_WEB | KC_FN_AI_SAVE_FOR_WEB |
| 0x7E30 | NP_AI_UNDO | KC_FN_AI_UNDO |
| 0x7E31 | NP_AI_SHOW_OR_HIDE_GUIDES | KC_FN_AI_SHOW_OR_HIDE_GUIDES |
| 0x7E32 | NP_AI_ZOOM_IN | KC_FN_AI_ZOOM_IN |
| 0x7E33 | NP_AI_ZOOM_OUT | KC_FN_AI_ZOOM_OUT |
| 0x7E34 | NP_FIGMA_SHOW_OR_HIDE_UI | KC_FN_FIGMA_SHOW_OR_HIDE_UI |
| 0x7E35 | NP_FIGMA_PIXEL_GRID | KC_FN_FIGMA_PIXEL_GRID |
| 0x7E36 | NP_FIGMA_ALIGN_LEFT | KC_FN_FIGMA_ALIGN_LEFT |
| 0x7E37 | NP_FIGMA_FLATTEN_SELECTION | KC_FN_FIGMA_FLATTEN_SELECTION |
| 0x7E38 | NP_FIGMA_STRIKETHROUGH | KC_FN_FIGMA_STRIKETHROUGH |
| 0x7E39 | NP_FIGMA_ZOOM_IN | KC_FN_FIGMA_ZOOM_IN |
| 0x7E3A | NP_FIGMA_ZOOM_OUT | KC_FN_FIGMA_ZOOM_OUT |
| 0x7E3B | NP_TOG_CAP_IND | KC_FN_TOG_CAP_IND |
| 0x7E3C | NP_TOG_SIDE_LED | KC_FN_TOG_SIDE_LED |
| 0x7E3D | NP_FN_REVERSE | KC_F_REVERSE |
| 0x7E3F | NP_MAC_SRT | KC_FN_MAC_SRT |
| 0x7E40 | NP_WIN_LOCK_SCREEN | KC_FN_WIN_LOCK_SCREEN |
| 0x7E41 | NP_MAC_LOCK_SCREEN | KC_FN_MAC_LOCK_SCREEN |
| 0x7E42 | NP_MAC_FINDER_SEARCH | KC_FN_MAC_FINDER_SEARCH |
| 0x7E43 | NP_MAC_FORCE_QUIT | KC_FN_MAC_FORCE_QUIT |
| 0x7E44 | NP_MAC_KC_EMOJI | KC_FN_MAC_KC_EMOJI |
| 0x7E45 | NP_WIN_BACK_2_DESKTOP | KC_FN_WIN_BACK_2_DESKTOP |
| 0x7E46 | NP_WIN_TASK_MANAGER | KC_FN_WIN_TASK_MANAGER |
| 0x7E47 | NP_TOUCH_SWITCH | KC_FN_TOUCH_SWITCH |
| 0x7E48 | NP_WIN_SWITCH_DESKTOPS_LEFT | KC_FN_WIN_SWITCH_DESKTOPS_LEFT |
| 0x7E49 | NP_WIN_SWITCH_DESKTOPS_RIGHT | KC_FN_WIN_SWITCH_DESKTOPS_RIGHT |
| 0x7E4A | NP_MAC_SWITCH_DESKTOPS_LEFT | KC_FN_MAC_SWITCH_DESKTOPS_LEFT |
| 0x7E4B | NP_MAC_SWITCH_DESKTOPS_RIGHT | KC_FN_MAC_SWITCH_DESKTOPS_RIGHT |
| 0x7E4C | NP_WIN_TOUCH_PGM_LEFT | KC_FN_WIN_TOUCH_PGM_LEFT |
| 0x7E4D | NP_WIN_TOUCH_PGM_RIGHT | KC_FN_WIN_TOUCH_PGM_RIGHT |
| 0x7E4E | NP_MAC_TOUCH_PGM_LEFT | KC_FN_MAC_TOUCH_PGM_LEFT |
| 0x7E4F | NP_MAC_TOUCH_PGM_RIGHT | KC_FN_MAC_TOUCH_PGM_RIGHT |
| 0x7E50 | NP_CTRL_CENTER | KC_FN_WIN_CTRL_CENTER |
| 0x7E51 | NP_WINDOW_WELT_LEFT | KC_FN_WINDOW_WELT_LEFT |
| 0x7E52 | NP_WINDOW_WELT_RIGHT | KC_FN_WINDOW_WELT_RIGHT |
| 0x7E53 | NP_MAC_SHOW_DESKTOP | KC_FN_MAC_SHOW_DESKTOP |
| 0x7E54 | NP_MAC_LINGO_SWITCH | KC_FN_MAC_LINGO_SWITCH |
| 0x7E55 | NP_WIN_DICTATE | KC_FN_WIN_DICTATE |
| 0x7E56 | NP_FLEXO1 | KC_FN_FLEXO1 |
| 0x7E57 | NP_WIN_REPORT_REVERSE | KC_FN_WIN_REPORT_REVERSE |

Quirks [code]: duplicate rows are real — `0x7821` is listed for both "previous light" and "light toggle" (on read the later entry wins, so `0x7821` displays as `KC_FN_LIGHT_TOGGLE`); `MAC_PRT`/`MAC_PRTA` (`7E0A/7E0B`) are used for both the Mac and Windows screenshot entries (the
app swaps the label by mode, `keycodes.js` fn `l`/`r`); `RGB_HUI` is labelled "colour down" and `RGB_HUD` "colour
up", `RGB_MODE_REVERSE` "next light", `RGB_MODE_FORWARD` "previous light" in the vendor map (kept as is).
Media-key groups are firmware-gated in the UI: `extendedV3` ≥ 1.0.11.6, `extendedV4` ≥ 1.0.14.6
(`devices_features.js:1433-1470`); which exact keys are in each group is in module 97075 (`ae/se/ce` arrays, not
excerpted).

### 6.3 SOCD pairs  [code] `selfdev_helpers.js:902-1082` (class `Jt`), `protocol_commands.js:2558-2763`

- Table: 2 modes × 128 bytes = 32 records × 4 bytes per mode. Record `id` at offset `mode*128 + 4*id`:
  `[keycode_hi, keycode_lo, partner_id, flag]`.
- Keymap entry of each of the two keys: `7F <id>` (id 0..31 used; range reserved up to 63).
- `flag`: 1 if the key's priority is "LastWin" or "OwnWin", 0 for "Nature/neutral" or "BondWin". Decoding of the
  pair `(thisFlag<<1)|partnerFlag`: 0 → neutral (both cancel), 1 → partner wins, 2 → this key wins, 3 → last input
  wins (`parsePriority`).
- Creating a pair: pick the two lowest free ids, write both records (`B6`; one 8-byte packet if consecutive ids),
  then write `7F id` into both keymap slots (`B3`).
- Offered for every self-dev keyboard in the UI (main.js module 61390).

### 6.4 Tap Dance  [code] `selfdev_helpers.js:1161-1216` (class `on`), `protocol_commands.js:2771-2914`

- Table: 2 modes × 256 bytes = 32 records × 8 bytes. Record for id (64..95) at `mode*256 + 8*(id-64)`:
  `[tap_hi, tap_lo, doubleTap_hi, doubleTap_lo, hold_hi, hold_lo, delay_hi, delay_lo]` — delay is **big-endian**
  ms, clamped by the app to 10..1000.
- Keymap entry: `7F <id>` with id = 64 + slot.
- Feature-gated for Air75 V3: firmware ≤ 0.0.10.6 or ≥ 1.0.1.5 (`devices_features.js:2488-2520`).

### 6.5 Toggle keys (TGL)  [code] `selfdev_helpers.js:1218-1262` (class `cn`), `protocol_commands.js:2411-2522`

- Table: 2 modes × 64 bytes = 32 records × 2 bytes. Record for id (128..159) at `mode*64 + 2*(id-128)`:
  `[keycode_hi, keycode_lo]` (the key that is toggled held/released).
- Keymap entry: `7F <id>` with id = 128 + slot. Gated: firmware ≤ 0.0.10.6 or ≥ 1.0.2.5.

### 6.6 Not available on this API  [code]

`setMTKey`, `setHTKey` throw "Method not implemented"; DKS, RS, per-key actuation/rapid trigger, calibration,
gamepad are stubs or absent (`protocol_commands.js:2405, 2524, 2530, 3526-3660`). Combos: nothing in the bundle.

---

## 7. Lighting

### 7.1 Light state block — `D5` read / `D6` write, per mode  [code] `lighting.js:338-560` (class `Cn`, table `mn`), base parsers `lighting.js:15-120`

Block length 22 bytes on firmware ≥ 1.0.17.6 (`presetShapeLightMode`), otherwise the app reads 17. Header mode
byte selects the Mac/Win copy. `D6` writes raw bytes at `offset` = field offset below (the app merges adjacent
changed fields into one write).

| Off | Field | Values | Demo [emulator] |
|---|---|---|---|
| 0 | **backlight** effect id | §7.2 | 02 |
| 1 | backlight brightness | 0..100 (app clamps) | 64 (100) |
| 2 | backlight speed, **inverted**: `wire = 4 - ui`, both 0..4 (ui 4 = fastest → wire 0) | 0..4 | 02 |
| 3 | backlight direction | 0 or 1 (UI: two buttons; which is left/up vs right/down is not derivable — UNKNOWN) | 00 |
| 4 | backlight `isRGB` | 0/1. UI toggle: 1 = multicolour/rainbow, 0 = use the single colour below [inferred from UI wiring: picking a colour sends `isRGB=0`+colour] | 01 |
| 5 | backlight `colorIndex` | passed through unmodified; no UI writes it for this model — semantics UNKNOWN | 00 |
| 6..8 | backlight colour R, G, B | | 00 09 FF |
| 9 | **side light** effect id | §7.3 | 02 |
| 10 | side brightness | 0..100 | 64 |
| 11 | side speed (inverted as above) | 0..4 | 04 |
| 12 | side `isRGB` | 0/1 | 00 |
| 13 | side `colorIndex` | UNKNOWN semantics | 00 |
| 14..16 | side colour R, G, B | | 00 E2 00 |
| 17 | preset shape id (low 3 bits) | 0..7, §7.2 | 00 |
| 18..20 | shape colour R, G, B | | FF 00 00 |
| 21 | shape speed (inverted) | 0..4 | 04 |

Notes [code]: when the app changes only brightness it sends a 1-byte write at offset 1 (backlight) or 10 (side).
After other changes it may re-send brightness as a separate packet. "Light off" in the UI is brightness 0 (the
previous value is remembered host-side; default restore value 40).

### 7.2 Backlight effect ids  [code] `lighting.js:598-622` (enum `CR`), `lighting.js` (list `_`, config `O` at :1126), `light_modes.json`

| Id | Enum | UI label (en-US) | UI controls |
|---|---|---|---|
| 0 | CUSTOM_MODE | (in enum, **not offered** for this model) | |
| 1 | SPECTRUM_MODE | Ray | speed (+colour) |
| 2 | GRADIENT_MODE | Stair | colour |
| 3 | STATIC_MODE | Static | colour |
| 4 | BREATHE_MODE | Breath | colour, speed |
| 5 | FLOWER_MODE | Flower | speed (+colour) |
| 6 | WAVE_MODE | Wave | colour, speed, direction (up/down) |
| 7 | WAVE_UPR_MODE | Ripple ("UpAndDownWave") | colour, speed, direction (left/right) |
| 8 | FOUNTAIN_MODE | Spout | colour, speed, direction (up/down) |
| 9 | GLISTEN_MODE | Galaxy | colour, speed |
| 10 | VORTEX_MODE | Rotation | colour, speed, direction (left/right) |
| 11 | RIPPLE_MODE | Ripple | colour, speed |
| 12 | SINGLE_MODE | Point | colour, speed |
| 13 | CELL_MODE | Grid | colour, speed |
| 14 | ACROSS_MODE | Time ("FlowingLight") | colour, speed |
| 15 | RAIN_MODE | Rain | colour, speed |
| 16 | WAVE_BAR_MODE | Ribbon | speed |
| 17 | GAMING_MODE | Gaming | colour, speed, no RGB toggle |
| 18 | IDENTIFY_MODE | Identify | colour, speed, no RGB toggle |
| 19 | WINDMILL_MODE | Windmill | colour, speed, no RGB toggle |
| 20 | DIAGONAL_MODE | Diagonal | speed |
| 21 | SIGNAL_CUSTOM_MODE | Custom (per-key, §7.4) | fw ≥ 1.0.16.6 |
| 22 | PRESET_SHAPE_MODE | Shape | colour, speed, shape, shape colour, shape speed; fw ≥ 1.0.17.6 |

Preset shapes (byte 17) [code] chunk 779: 0 Heart, 1 Smiley, 2 Crying Face, 3 Butterfly, 4 Crescent Moon,
5 Right Arrow, 6 Left Arrow, 7 Four-leaf Clover.

Value `0xFF` = `OFF_MODE` exists only in the Hall-effect enum (`To`) — not known to apply here.

### 7.3 Side light effect ids  [code] `lighting.js:624-636` (enum `bh`), list `w` + Rhythm insert (:1126-1150)

| Id | Enum | UI label | UI controls |
|---|---|---|---|
| 0 | ACROSS_MODE | Time ("FlowingLight") | colour, speed |
| 1 | RAINBOW_MODE | Neon | speed |
| 2 | STATIC_MODE | Static | colour |
| 3 | BREATHE_MODE | Breathe | colour |
| 4 | RHYTHM | Rhythm | colour |

The UI calls the Air75 V3 side LEDs "Side Light" (`ColorPage.Striplight`), 20 LEDs.

### 7.4 Per-key custom colours — `D8` SetSignalColor  [code] `protocol_commands.js:1207-1300`

- Payload: a sequence of 4-byte tuples `[ledIndex, R, G, B]`, up to 14 tuples (56 bytes) per packet; header
  `len = 4*n`, header `offset` = number of payload bytes already sent in this call (0, 56, 112…; almost certainly
  ignored by firmware [inferred]), header mode byte = mode.
- Only meaningful when backlight effect = 21 (the app switches to mode 21 before editing) and firmware ≥ 1.0.16.6.
- `ledIndex` comes from the key-position → LED map (§9.3). The app rejects key positions with no LED.
- Side LEDs (84..103): the firmware stores them but nothing ever shows them; index 104 must never be sent
  (§16.1). The driver and the schema accept LED 0..83 only (`nuphy.PER_KEY_LEDS`).

### 7.5 Reading live LED colours — `D2` GetKeyLightColor  [code] `protocol_commands.js:1712-1810`

Reads `3 * (keyLight + sideLight) = 312` bytes in 54-byte chunks: `[R,G,B]` for LED 0..103 as currently displayed.
The app polls this (≥ 70 ms apart) to animate its on-screen preview. LEDs 84..103 are the side light
(`whereIndexes.sidelightColors = [-20]` = last 20). [emulator] image present in `emulator.js` (`lightColorData`).
In the firmware this is the LED driver's output buffer, not the `D8` table (§16.1).

### 7.6 Indicator LEDs

No command addresses indicator LEDs (caps lock, battery, connection). Only keycodes exist: `NP_TOG_CAP_IND
(7E3B)`, `NP_TOG_SIDE_LED (7E3C)`, `NP_BAT_SHOW (7E15)`, `NP_TOGGLE_RGB_SW (7E18)`. UNKNOWN otherwise.

---

## 8. Macros  [code] `protocol_commands.js:3059-3493`, `macros.js:315-455` (class `Oe`)

- Per mode: a **2048-byte** area (`It`), read with `C2` and written with `C3` at `mode*2048 + addr`.
- Bytes 0..63: pointer table, 32 × little-endian u16. Entry `i` = byte address (within the 2048-byte area, so ≥ 64)
  of macro `i`'s first action. Macro ids 0..31.
- From byte 64: actions, 4 bytes each:

  | Byte | Meaning |
  |---|---|
  | 0 | delay low (ms) |
  | 1 | delay high (ms) — little-endian u16, the delay **after** this action |
  | 2 | flags: bit 6 (`0x40`) = 1 key **down** / 0 key **up**; bit 7 (`0x80`) = last action of the macro |
  | 3 | keycode, **8-bit only** (firmware code ≤ 0xFF: basic keys, modifiers `E0..E7`, media `A8..`, mouse buttons `D1..D5`, wheel `D9..DC`). Codes with a non-zero high byte are rejected by the app. |

- Capacity: (2048 − 64) / 4 = **496 actions per mode**, shared by the 32 macros. The driver always writes an
  end marker after the last macro, so it accepts 495.
- Unused pointers: before every write the app fills each pointer that is 0 with the address of the first free
  block (or `0xFFFF` if there is none) and writes an end marker `00 00 80 00` at the start of every free block —
  i.e. an unused macro points at an immediate "end" action. On read, a pointer ≤ 63 means "no macro"; a macro whose
  first action is an end action is treated as empty; an all-zero 4-byte action stops parsing.
- The app keeps a block allocator and may **move** macro data when compacting; it then rewrites the pointer table
  (always re-sent in full, 64 bytes at address 0) plus the modified blocks.
- Binding a key: keymap entry `77 <id>` (`setMacroKey`, :3315). No loop count / repeat mode exists for this API
  (`macroLoop: false`; the loop parameter is validated 0..255 but not transmitted).
- Delete: host-side free + pointer set to 0 (then replaced as above) + end marker.
- Recording uses `C1 01` and the `0xC1` key reports (§2.4), then `C1 00`.
- Clearing all macros of a mode: write 2048 zero bytes (`resetKeyboardData`).

---

## 9. Air75 V3 ANSI device definition

Machine-readable: the `keys` list in `air75ctl/data/nuphy_air75v3.json`.

### 9.1 Geometry  [emulator] (demo image `baseData`; the real values come from `A0` at run time)

6 rows × 16 columns matrix (96 slots, 83 used by keys + 1 knob press) + 2 extra entries (knob rotation) = 98 keycode
slots, 196 bytes per layer, 8 layers (2 modes × 4), 1568 bytes total keymap.

### 9.2 Matrix index → physical key  [code]+[emulator]

How the app does it [code] (`api_base.js` class `w`, `protocol_commands.js:672`, `layout_air75v3.js`): the bundle
contains **no** static matrix table. It reads default layer 4 (Windows base) with `B1`, converts each keycode to
its app code and assigns matrix index → the first not-yet-used UI key position whose legend has that keycode
(Fn key matches any `MO()`; `MAC_PRTA` matches the screenshot key). The table below is that algorithm applied to
the **demo-mode image**, so it is exact only if the real firmware's default layer 4 equals the demo image.
`keyPos` = index in the UI layout array (`layout_air75v3.js`), `x/y/w` in key units.

| keyPos | default label (layout) | x | y | w | matrix idx | row,col | LED idx |
|---|---|---|---|---|---|---|---|
| 0 | ESC | 0 | 0 | 1 | 0 | 0,0 | 0 |
| 1 | F1 | 1 | 0 | 1 | 1 | 0,1 | 1 |
| 2 | F2 | 2 | 0 | 1 | 2 | 0,2 | 2 |
| 3 | F3 | 3 | 0 | 1 | 3 | 0,3 | 3 |
| 4 | F4 | 4 | 0 | 1 | 4 | 0,4 | 4 |
| 5 | F5 | 5 | 0 | 1 | 5 | 0,5 | 5 |
| 6 | F6 | 6 | 0 | 1 | 6 | 0,6 | 6 |
| 7 | F7 | 7 | 0 | 1 | 7 | 0,7 | 7 |
| 8 | F8 | 8 | 0 | 1 | 8 | 0,8 | 8 |
| 9 | F9 | 9 | 0 | 1 | 9 | 0,9 | 9 |
| 10 | F10 | 10 | 0 | 1 | 10 | 0,10 | 10 |
| 11 | F11 | 11 | 0 | 1 | 11 | 0,11 | 11 |
| 12 | F12 | 12 | 0 | 1 | 12 | 0,12 | 12 |
| 13 | FN_WIN_AREA_SCREENSHOT | 13 | 0 | 1 | 13 | 0,13 | 13 |
| 14 | INSERT | 14 | 0 | 1 | 14 | 0,14 | 14 |
| 15 | VOL_DOWN (knob CCW) | 15 | 0 | 1 | 96 | extra 0 | 83 |
| 16 | MUTE (knob press) | 14.96 | 0 | 1 | 60 | 3,12 | 83 |
| 17 | VOL_UP (knob CW) | 15.7 | -1 | 1 | 97 | extra 1 | - |
| 18 | GRAVE | 0 | 1.04 | 1 | 16 | 1,0 | 15 |
| 19 | 1 | 1 | 1.04 | 1 | 17 | 1,1 | 16 |
| 20 | 2 | 2 | 1.04 | 1 | 18 | 1,2 | 17 |
| 21 | 3 | 3 | 1.04 | 1 | 19 | 1,3 | 18 |
| 22 | 4 | 4 | 1.04 | 1 | 20 | 1,4 | 19 |
| 23 | 5 | 5 | 1.04 | 1 | 21 | 1,5 | 20 |
| 24 | 6 | 6 | 1.04 | 1 | 22 | 1,6 | 21 |
| 25 | 7 | 7 | 1.04 | 1 | 23 | 1,7 | 22 |
| 26 | 8 | 8 | 1.04 | 1 | 24 | 1,8 | 23 |
| 27 | 9 | 9 | 1.04 | 1 | 25 | 1,9 | 24 |
| 28 | 0 | 10 | 1.04 | 1 | 26 | 1,10 | 25 |
| 29 | MINUS | 11 | 1.04 | 1 | 27 | 1,11 | 26 |
| 30 | EQUAL | 12 | 1.04 | 1 | 28 | 1,12 | 27 |
| 31 | BACKSPACE | 13 | 1.04 | 2.06 | 29 | 1,13 | 28 |
| 32 | PAGE_UP | 15.06 | 1.04 | 1 | 31 | 1,15 | 29 |
| 33 | TAB | 0 | 2.08 | 1.52 | 32 | 2,0 | 30 |
| 34 | Q | 1.52 | 2.08 | 1 | 33 | 2,1 | 31 |
| 35 | W | 2.52 | 2.08 | 1 | 34 | 2,2 | 32 |
| 36 | E | 3.52 | 2.08 | 1 | 35 | 2,3 | 33 |
| 37 | R | 4.52 | 2.08 | 1 | 36 | 2,4 | 34 |
| 38 | T | 5.52 | 2.08 | 1 | 37 | 2,5 | 35 |
| 39 | Y | 6.52 | 2.08 | 1 | 38 | 2,6 | 36 |
| 40 | U | 7.52 | 2.08 | 1 | 39 | 2,7 | 37 |
| 41 | I | 8.52 | 2.08 | 1 | 40 | 2,8 | 38 |
| 42 | O | 9.52 | 2.08 | 1 | 41 | 2,9 | 39 |
| 43 | P | 10.52 | 2.08 | 1 | 42 | 2,10 | 40 |
| 44 | LEFT_BRACKET | 11.52 | 2.08 | 1 | 43 | 2,11 | 41 |
| 45 | RIGHT_BRACKET | 12.52 | 2.08 | 1 | 44 | 2,12 | 42 |
| 46 | BACKSLASH | 13.52 | 2.08 | 1.54 | 45 | 2,13 | 43 |
| 47 | PAGE_DOWN | 15.06 | 2.08 | 1 | 47 | 2,15 | 44 |
| 48 | CAPS_LOCK | 0 | 3.12 | 1.79 | 48 | 3,0 | 45 |
| 49 | A | 1.79 | 3.12 | 1 | 49 | 3,1 | 46 |
| 50 | S | 2.79 | 3.12 | 1 | 50 | 3,2 | 47 |
| 51 | D | 3.79 | 3.12 | 1 | 51 | 3,3 | 48 |
| 52 | F | 4.79 | 3.12 | 1 | 52 | 3,4 | 49 |
| 53 | G | 5.79 | 3.12 | 1 | 53 | 3,5 | 50 |
| 54 | H | 6.79 | 3.12 | 1 | 54 | 3,6 | 51 |
| 55 | J | 7.79 | 3.12 | 1 | 55 | 3,7 | 52 |
| 56 | K | 8.79 | 3.12 | 1 | 56 | 3,8 | 53 |
| 57 | L | 9.79 | 3.12 | 1 | 57 | 3,9 | 54 |
| 58 | SEMICOLON | 10.79 | 3.12 | 1 | 58 | 3,10 | 55 |
| 59 | QUOTE | 11.79 | 3.12 | 1 | 59 | 3,11 | 56 |
| 60 | ENTER | 12.79 | 3.12 | 2.32 | 61 | 3,13 | 57 |
| 61 | HOME | 15.11 | 3.12 | 1 | 63 | 3,15 | 58 |
| 62 | LSFT | 0 | 4.14 | 2.28 | 64 | 4,0 | 59 |
| 63 | Z | 2.28 | 4.14 | 1 | 66 | 4,2 | 60 |
| 64 | X | 3.28 | 4.14 | 1 | 67 | 4,3 | 61 |
| 65 | C | 4.28 | 4.14 | 1 | 68 | 4,4 | 62 |
| 66 | V | 5.28 | 4.14 | 1 | 69 | 4,5 | 63 |
| 67 | B | 6.28 | 4.14 | 1 | 70 | 4,6 | 64 |
| 68 | N | 7.28 | 4.14 | 1 | 71 | 4,7 | 65 |
| 69 | M | 8.28 | 4.14 | 1 | 72 | 4,8 | 66 |
| 70 | COMMA | 9.28 | 4.14 | 1 | 73 | 4,9 | 67 |
| 71 | DOT | 10.28 | 4.14 | 1 | 74 | 4,10 | 68 |
| 72 | SLASH | 11.28 | 4.14 | 1 | 75 | 4,11 | 69 |
| 73 | RSFT | 12.28 | 4.14 | 1.82 | 76 | 4,12 | 70 |
| 74 | UP | 14.1 | 4.14 | 1 | 78 | 4,14 | 71 |
| 75 | END | 15.1 | 4.14 | 1 | 79 | 4,15 | 72 |
| 76 | LCTL | 0 | 5.18 | 1.25 | 80 | 5,0 | 73 |
| 77 | LGUI | 1.25 | 5.18 | 1.25 | 81 | 5,1 | 74 |
| 78 | LALT | 2.5 | 5.18 | 1.25 | 82 | 5,2 | 75 |
| 79 | SPACE | 3.75 | 5.18 | 6.5 | 86 | 5,6 | 76 |
| 80 | RALT | 10.25 | 5.18 | 1 | 90 | 5,10 | 77 |
| 81 | FN1 | 11.25 | 5.18 | 1 | 91 | 5,11 | 78 |
| 82 | RCTL | 12.25 | 5.18 | 1 | 92 | 5,12 | 79 |
| 83 | LEFT | 13.25 | 5.18 | 1 | 93 | 5,13 | 80 |
| 84 | DOWN | 14.25 | 5.18 | 1 | 94 | 5,14 | 81 |
| 85 | RIGHT | 15.25 | 5.18 | 1 | 95 | 5,15 | 82 |

Unused matrix slots (always `KC_NO` in the demo image): row 0 col 15; rows 1-3 col 14; row 4 cols 1, 13;
row 5 cols 3, 4, 5, 7, 8, 9. Knob: press = matrix (3,12) = idx 60; rotate CCW = extra 0 (idx 96);
rotate CW = extra 1 (idx 97).

### 9.3 LEDs  [code] `protocol_commands.js:728-746`, `devices_features.js:2488-2525`

`lightCount = { keyLight: 84, sideLight: 20, skipPos: 14, skipSize: 3 }`.
LED index for a key position (`ledIndexByKeyPosition`), as computed by `createLightMapping`:

- keyPos 0..14 → LED 0..14 (Esc … Ins)
- keyPos 15 and 16 (knob CCW / knob press) → LED 83; keyPos 17 (knob CW) → none
- keyPos 18..85 → LED keyPos − 3 (15..82), i.e. LEDs are numbered in reading order row by row
- keyPos 87..106 → LED 84..103 = the 20 side-light LEDs (keyPos 86 → none)

So LEDs 0..82 = the 83 keys in reading order, LED 83 = knob/accessory position, LEDs 84..103 = side light. The
physical ordering of the 20 side LEDs is UNKNOWN (not described in the bundle). Per-key table: column "LED idx"
above.

### 9.4 Feature flags the app uses for this model  [code] `devices_features.js:1388-1432, 2488-2525`

| Flag | Value |
|---|---|
| isMechanical / API | true → SelfDevKeyboardApi |
| modeNames | `["Mac", "Windows"]` (mode 0, mode 1) |
| hasSelectControl | true → "Accessory Switch" setting Knob(0)/Button(1) (§10.3) |
| macroSupportedKeyTypes | Keyboard, MouseKey, MouseWheel |
| macroLoop | false |
| sleep / sleepTime / deepSleep | true / true / true |
| tapDance | fw ≤ 0.0.10.6 or ≥ 1.0.1.5 |
| tgl | fw ≤ 0.0.10.6 or ≥ 1.0.2.5 |
| signalCustomLightMode (effect 21, `D8`) | fw ≥ 1.0.16.6 |
| presetShapeLightMode (effect 22, 22-byte light block) | fw ≥ 1.0.17.6 |
| wireless | true; dongleType `U1` |
| appHotKey | true (PS/AI/Figma shortcut keycodes) |
| gradientMode, lightSeparate, gamepadMode | false |
| touch bar | false (Node 75/100 only) |
| battery display | false (WH80 only) |
| `KC_F_REVERSE` key | fw ≥ 1.0.5.6 |
| media key groups | extendedV3 fw ≥ 1.0.11.6; extendedV4 fw ≥ 1.0.14.6 |

### 9.5 Default keymap  [emulator] (demo image, chunk 513 — **not** read from a real keyboard)

`____` = `KC_TRANSPARENT`, `xx` = `KC_NO`, `NP:` = NuPhy custom code (§6.2). Layer 6 has `MO(2)` at (5,12) in the
image where `MO(6)` would be expected — reproduced as found.

Layer 0 (mode 0 / Mac, base):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ESCAPE | F14 | F15 | NP:MAC_TASK | NP:MAC_SEARCH | NP:MAC_VOICE | NP:MAC_DND | MEDIA_PREV_TRACK | MEDIA_PLAY_PAUSE | MEDIA_NEXT_TRACK | AUDIO_MUTE | AUDIO_VOL_DOWN | AUDIO_VOL_UP | NP:MAC_PRTA | INSERT | xx |
| 1 | GRAVE | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 0 | MINUS | EQUAL | BACKSPACE | xx | PAGE_UP |
| 2 | TAB | Q | W | E | R | T | Y | U | I | O | P | LEFT_BRACKET | RIGHT_BRACKET | BACKSLASH | xx | PAGE_DOWN |
| 3 | CAPS_LOCK | A | S | D | F | G | H | J | K | L | SEMICOLON | QUOTE | AUDIO_MUTE | ENTER | xx | HOME |
| 4 | LEFT_SHIFT | xx | Z | X | C | V | B | N | M | COMMA | DOT | SLASH | RIGHT_SHIFT | xx | UP | END |
| 5 | LEFT_CTRL | LEFT_ALT | LEFT_GUI | xx | xx | xx | SPACE | xx | xx | xx | RIGHT_GUI | MO(1) | RIGHT_CTRL | LEFT | DOWN | RIGHT |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 1 (mode 0 / Mac, Fn layer 1):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 | F10 | F11 | F12 | NP:MAC_PRT | ____ | xx |
| 1 | ____ | NP:LNK_BLE1 | NP:LNK_BLE2 | NP:LNK_BLE3 | NP:LNK_RF | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | NP:TOGGLE_RGB_SW | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | NP:TOG_CAP_IND | NP:DEV_RESET | NP:SLEEP | NP:BAT_SHOW | xx | ____ |
| 3 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | NP:RGB_TEST | ____ | ____ | ____ | MO(2) | RGB_SPD | RGB_SPI | ____ | ____ | xx | RGB_VAI | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | MO(1) | RGB_MODE_FORWARD | RGB_VAD | RGB_HUI |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 2 (mode 0 / Mac, Fn layer 2):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx |
| 1 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 3 | ____ | ____ | ____ | NP:DEBUG_STATUS | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | ____ | ____ | ____ | ____ | ____ | NP:SIDE_SPD | NP:SIDE_SPI | NP:TOG_SIDE_LED | ____ | xx | NP:SIDE_VAI | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | MO(2) | NP:SIDE_MOD | NP:SIDE_VAD | NP:SIDE_HUI |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 3 (mode 0 / Mac, Fn layer 3):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx |
| 1 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 3 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | ____ | ____ | ____ | ____ |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 4 (mode 1 / Win, base):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ESCAPE | F1 | F2 | F3 | F4 | F5 | F6 | F7 | F8 | F9 | F10 | F11 | F12 | NP:MAC_PRTA | INSERT | xx |
| 1 | GRAVE | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 0 | MINUS | EQUAL | BACKSPACE | xx | PAGE_UP |
| 2 | TAB | Q | W | E | R | T | Y | U | I | O | P | LEFT_BRACKET | RIGHT_BRACKET | BACKSLASH | xx | PAGE_DOWN |
| 3 | CAPS_LOCK | A | S | D | F | G | H | J | K | L | SEMICOLON | QUOTE | AUDIO_MUTE | ENTER | xx | HOME |
| 4 | LEFT_SHIFT | xx | Z | X | C | V | B | N | M | COMMA | DOT | SLASH | RIGHT_SHIFT | xx | UP | END |
| 5 | LEFT_CTRL | LEFT_GUI | LEFT_ALT | xx | xx | xx | SPACE | xx | xx | xx | RIGHT_ALT | MO(5) | RIGHT_CTRL | LEFT | DOWN | RIGHT |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 5 (mode 1 / Win, Fn layer 1):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | BRIGHTNESS_DOWN | BRIGHTNESS_UP | ____ | ____ | ____ | ____ | MEDIA_PREV_TRACK | MEDIA_PLAY_PAUSE | MEDIA_NEXT_TRACK | AUDIO_MUTE | AUDIO_VOL_DOWN | AUDIO_VOL_UP | NP:MAC_PRT | ____ | xx |
| 1 | ____ | NP:LNK_BLE1 | NP:LNK_BLE2 | NP:LNK_BLE3 | NP:LNK_RF | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | NP:TOGGLE_RGB_SW | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | NP:TOG_CAP_IND | NP:DEV_RESET | NP:SLEEP | NP:BAT_SHOW | xx | ____ |
| 3 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | NP:RGB_TEST | ____ | ____ | ____ | MO(6) | RGB_SPD | RGB_SPI | ____ | ____ | xx | RGB_VAI | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | MO(5) | RGB_MODE_FORWARD | RGB_VAD | RGB_HUI |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 6 (mode 1 / Win, Fn layer 2):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx |
| 1 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 3 | ____ | ____ | ____ | NP:DEBUG_STATUS | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | ____ | ____ | ____ | ____ | ____ | NP:SIDE_SPD | NP:SIDE_SPI | NP:TOG_SIDE_LED | ____ | xx | NP:SIDE_VAI | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | MO(2) | NP:SIDE_MOD | NP:SIDE_VAD | NP:SIDE_HUI |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

Layer 7 (mode 1 / Win, Fn layer 3):

| r\c | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx |
| 1 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 2 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ |
| 3 | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | AUDIO_MUTE | ____ | xx | ____ |
| 4 | ____ | xx | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | ____ | xx | ____ | ____ |
| 5 | ____ | ____ | ____ | xx | xx | xx | ____ | xx | xx | xx | ____ | ____ | ____ | ____ | ____ | ____ |

extra[0..1] (idx 96, 97): AUDIO_VOL_DOWN, AUDIO_VOL_UP

---

## 10. Settings

### 10.1 Keyboard function block — `E1` read / `E2` write, 4 bytes, **per mode**  [code] `protocol_commands.js:907-1043, 1444-1710`

| Byte | Field | Encoding |
|---|---|---|
| 0 | debounce ("stabilization" / "Anti-wobbliness level") | wire 1 = Low (UI value 0), 2 = Intermediate (UI 3), 3 = High (UI 7). Read map `[0,0,3,7][wire]`. The UI values 0/3/7 look like milliseconds but the unit is not stated — UNKNOWN. |
| 1 | disable Win key | 0/1 |
| 2 | disable Alt+F4 | 0/1 |
| 3 | disable Alt+Tab | 0/1 |

Single-field writes use `E2` with offset = byte index, len 1, mode in header. [emulator] demo: `02 00 00 00` both modes.

Not present for this API (hard-coded 0/false in `getKeyboardFunc`): polling/report rate, tick rate, NKRO toggle,
"game optimisation", speed mode. The `SetDebounceTime (E3)` command exists in the enum but is unused.
NKRO and USB polling rate: nothing in the bundle for this model — UNKNOWN (QMK `NK_TOGG 0x7013` exists in the
embedded keycode enum but the app never emits it).

### 10.2 Sleep — `F3` read (4 bytes) / `F5` write, global  [code] `protocol_commands.js:1570-1668, 1812`

| Byte | Field | Notes |
|---|---|---|
| 0 | auto-sleep enable | 0/1 |
| 1 | "Level 1 sleep" time | **minutes**; UI range 5..127 (lights off) |
| 2 | "Level 2 / deep sleep" time | **minutes**; UI range 5..127 (lights + radio off) |
| 3 | not interpreted by the app — UNKNOWN | demo: 04 |

Writes: enable only → `F5` offset 0 len 1 `[en]`; time changes → read 4 bytes with `F3`, patch byte 1 or 2, write
all 4 back with `F5` offset 0 len 4; import → offset 0 len 3. [emulator] demo `01 06 18 04` (on, 6 min, 24 min).
Change notification: report `0xF4`.

### 10.3 Host-defined blob ("AppDefine") — `FA` size, `FB` read, `FC` write  [code] `protocol_commands.js:2916-3050`, `api_base.js` (setModeName/getReminderTime)

Opaque storage the firmware keeps for the app. Size = `(b0<<8)|b1` of the `FA` reply ([emulator] `03 BA` → 954).

| Offset | Len | Content |
|---|---|---|
| 0 | 56 | mode 0 display name, UTF-8, zero padded |
| 56 | 56 | mode 1 display name |
| 112 | 56 | "reminder time" ASCII string (app-internal) |
| 168 | 1 | accessory ("select control") type: **0 = Knob, 1 = Button/Key**. The UI says to set it to match the physical accessory at the top-right. Whether firmware behaviour depends on it is UNKNOWN. |
| 169.. | | unused by the app |

### 10.4 Touch bar — `E5`/`E6` (Node series only; **not applicable to Air75 V3**)  [code] `selfdev_helpers.js:1528-1610`

10-byte block: `[0]` trigger count (UI 1..25), `[1]` enable, `[2]` double-click enable, `[3]` triple-click enable,
`[4]` left-slide enable, `[5]` right-slide enable.

### 10.5 Debug facilities  [code]

`FE` + `01/00`: enable/disable firmware log stream (reports `0xFE`, §2.4). `C1` + `01/00`: key event stream.

---

## 11. Reset operations  [code] `protocol_commands.js:1887-2042`

| Operation | Packets |
|---|---|
| Restore one layer | `B4` offset = layer, len 1, payload `00` |
| Reset one mode (`resetMode(m)`) | `C3` 2048 zero bytes at `m*2048`; `B7` (len 0); `BA` (len 0); `FC` 56 zero bytes at `56*m`; `B4` offset `4*m`, len 4, payload `00 00 00 00`. Note `B7`/`BA` clear SOCD/TapDance for **both** modes. |
| Reset keyboard (`resetKeyboard`) | `C3` 4096 zero bytes at 0; `B7`; `BA`; `FC` 112 zero bytes at 0; then **`F1` RestoreFactory** (len 0). Firmware answers and later emits report `0xF2` ([emulator]: 200 ms later). |

`F1` scope on real firmware (pairing data? light settings?) is UNKNOWN. Treat `F1` as destructive.

---

## 12. Hall-effect-only protocol (NOT applicable to Air75 V3)

For completeness — a driver for PID 0x1028 must not send these. HE models (Field75 HE, Air60 HE, Halo65 HE,
Gem80 HE, Air75 HE, Halo65 HE Pro, BH65 HE, WH80, Kick75, Type2nd, …; `isMechanical: false`) use class `Pt`
[code] `module_86736_full.js`, `protocol_codec.js` (modules 64177, 99726):

- Same 64-byte frame and checksum, but **no XOR key** and byte 7 always 0: `[55, cmd, 00, sum(4..63), len, offLo,
  offHi, 00, data…]`.
- Command enum `EG`: `01` QuickCommStart, `02` QuickCommEnd, `03` GetInfo, `04` GetBase, `05` GetFunc, `06` SetFunc,
  `07` GetDefaultKeyMatrix, `08` GetUseKeyMatrix, `09` SetUseKeyMatrix, `0A` GetLedDefine, `0B` SetLedDefine,
  `0C` GetMacro, `0D` SetMacro, `10` GetGamepad, `11` SetGamepad, `A0` GetKeyRTInfo, `A1` SetKeyRTInfo,
  `A2` GetDKSInfo, `A3` SetDKSInfo, `A4` GetMtKeyInfo, `A5` SetMtKeyInfo, `A6` GetTglKeyInfo, `A7` SetTglKeyInfo,
  `A8` StartCalibration, `A9` EndCalibration, `AA` GetCalibrationInfo, `DD` LedSyncDownload, `DE` LedSyncUpload,
  `EE` RestoreFactorySettings, `F1` GetAppDefine, `F2` SetAppDefine. **The ids overlap the self-dev ids with
  different meanings** (e.g. HE `EE` = factory reset vs self-dev `EE` = set key; HE `A0/A1` = rapid-trigger data).
- HE unsolicited reports: `A0` calibration status, `A1` state change, `A2` keyboard reset, `A3` function config,
  `FA` dongle connection + battery.
- HE keymap entries are 3 bytes `(type, code0, code1)` with type enum `RU` (Keyboard 0x10, MouseKey 0x20, …).
- HE-only features: per-key actuation / rapid trigger / dead zones, switch-type selection, calibration, DKS,
  Mod-Tap (MT), HT, Rapid Shift (RS), gamepad/analog mode and curves, report rate, tick rate, game optimisation,
  macro loop modes, "quick command" batching, LED sync, battery report, wireless state report, dongle report rate.

---

## 13. DANGEROUS — do not send

Hard-block these in a driver. Source: [code] `firmware_update_DANGEROUS.js` (modules 24968, 64390),
`protocol_commands.js:1412`.

### 13.1 To the keyboard in normal mode (PID 0x1028) or to the dongle (PID 0x2620)

| What | Bytes | Effect |
|---|---|---|
| **SetIapMode** | cmd **`0xEF`**, built as `createCommand(0xEF, 0, 0)`: `55 EF 00 cs k k k k 00…` where `k` = session key (so with key 0: `55 EF 00 00 00 00 00 00 …`) | Reboots into the bootloader ("Upgrader", PID 0x0722 for the keyboard / 0x1020 for the U1 dongle). The app sends it without waiting for a reply and closes the device. The device stays in the bootloader until flashed/exited. |
| RestoreFactory | cmd `0xF1`, len 0 | Factory reset (not a brick risk, but wipes configuration; scope UNKNOWN). |
| Bulk zero writes | `C3`/`FC`/`B3` with large zero payloads, `B4`, `B7`, `BA` | Data loss only. |
| Unknown/unused ids | `E3`, `E4`, `BD`, `D1`, `FD`, and every id not in §4 | Behaviour UNKNOWN — do not probe with writes. |
| Hall-effect ("GCome") command set | §12 | Same ids, different meanings. In particular `EE` means "restore factory settings" on HE boards but "set XOR key" here — never reuse an HE driver path for PID 0x1028 or vice-versa. |

### 13.2 Keycodes that must never be written into a keymap or macro unintentionally

| Code | Name | Effect |
|---|---|---|
| `0x7E00` | `NP_RF_DFU` (app name `KC_FN_BOOT`) | puts the 2.4G/RF module into DFU [inferred from name] |
| `0x7C00` | `QK_BOOTLOADER` | QMK bootloader jump (in the embedded enum; never emitted by the app) |
| `0x7C03` | `QK_CLEAR_EEPROM` | QMK EEPROM clear (same remark) |
| `0x7C01` | `QK_REBOOT` | reboot |
| `0x7E13` | `NP_DEV_RESET` (app `KC_FN_RESET`) | keyboard reset key — present in the default Fn layer; resets settings when triggered [inferred] |
| `0x7E22..0x7E26` | `BLE_TEST_START/STOP`, `LOW_SLEEP_TEST`, `DEEP_SLEEP_TEST`, `SIDE_TEST` | factory test functions |

### 13.3 Bootloader / "Upgrader" protocol (PID 0x0722, and dongle bootloader 0x1020) — never open these PIDs

64-byte reports, **different framing** (no `0x55`, no checksum, no XOR) [code] `firmware_update_DANGEROUS.js:250-330, 350-470`:

| Byte 0 | Name | Layout |
|---|---|---|
| **`0x80`** | CMD_IAP_PROM (program) | `[80, n, addr0, addr1, addr2, addr3 (LE u32), data[n]…]`, n ≤ 56 for self-dev models (32 for HE) |
| **`0x81`** | CMD_IAP_ERASE (**flash erase**) | `[81, 07, 00, 00, 00, 00, flag]` with `flag = 2` when the image includes "e2Prom", else 0; for RF-module targets `[81, 07, vidLo, vidHi, pidLo, pidHi, 01]`. Reply timeout 5 s. |
| **`0x82`** | CMD_IAP_VERIFY | same layout as `0x80` |
| **`0x83`** | CMD_IAP_END | `[83, 02, 00, 00]` |
| **`0x84`** | CMD_IAP_SUCC | `[84, 01, 01]` |

Success reply for `0x80`/`0x82` is `resp[0] == 0 && resp[1] == 0`. Sequence: erase → program all → verify all →
end → succ, up to 3 rounds. A driver has no reason to ever talk to PID 0x0722/0x1020.

---

## 14. Dongle path (PID 0x2620, "NuPhy U1 Dongle")

[code] `devices_features.js:852-858`, `api_factory.js` (`tr`, `rr`), `firmware_update_DANGEROUS.js:1335-1600`
(class `E`), module 32621:

- The U1 dongle is registered with capability `dongle` **only** (not `keyboard|dongle`). The app's keyboard
  discovery (`tr`) and its `requestDevice` filter list (`rr`) only take devices with the `keyboard` capability,
  so **the web app never configures an Air75 V3 through the U1 dongle** — configuration is wired-USB only.
  (Only the WH80's dongle, PID 0x8F01, is `keyboard|dongle`, and it is routed to the HE class.)
- The dongle itself speaks the same self-dev framing on its own vendor interface (usage page 1, usage 0), used
  only by the firmware-update UI. Commands the app sends to it: `EE` SetSecretKey (init), `A1` GetFirmwareInfo
  (8 bytes, §5.1), `2F` GetDongelName (20 bytes: `[0]==1` → nothing paired, else ASCII name from byte 1 — exact
  format otherwise UNKNOWN), and `EF` SetIapMode (**dangerous**).
- No routing/wrapping bytes, no pass-through of keyboard commands, and no different timeouts are implemented for
  the U1 path (the dongle API uses the default 200 ms reply timeout / 3 retries rather than 1000 ms).
- Whether the dongle firmware forwards other self-dev commands (`A0`, `B2`, `D5`, …) to the paired keyboard over
  2.4 GHz is **UNKNOWN** — there is no code for it. Likewise the keyboard's behaviour over Bluetooth: no code.

---

## 15. Open questions (cannot be resolved statically)

1. **Is `0xEE` mandatory, and is un-keyed traffic accepted?** Emulator accepts key 0 without `0xEE`. Probe (read
   only): send `A0` un-keyed before any `0xEE`; if no/garbled reply, send `0xEE` with a known key and retry.
2. **Firmware fallback when key byte is 0** (`|| 0xAA` exists host-side only). Avoid by never sending 0.
3. **Reply layout on real hardware** (echoed header XORed? byte 2? checksum?) and any error indication for bad
   checksum / out-of-range offset. Probe: `A0`/`A1` and inspect the full 64 bytes; an out-of-range **read**
   (e.g. `B2` at offset ≥ 1568) to see how errors look.
4. **Real geometry and default keymap vs the demo image** (rows/cols/extra, layer count, matrix positions, the
   `MO(2)` oddity on layer 6). Probe: `A0`, then `B1` for all 8 layers (1568 bytes) and re-run the §9.2 matching.
5. **`GetBase` bytes 5..7, `GetSleepInfo` byte 3, firmware-info bytes 6..7** meaning. Probe: read and correlate.
6. **Light block details**: direction polarity, `colorIndex` meaning, actual block length on the installed
   firmware (17 vs 22), whether effect 0 / 0xFF are accepted. Probe: `D5` for both modes while changing effects
   with the keyboard's own Fn shortcuts and watching `0xD7` reports.
7. **LED order of the 20 side LEDs and LED 83**. Probe (read only): `D2` while a known side effect is running.
8. **Unused commands `D1` GetLightCount, `FD` GetDebugEnable** (reads by name) — a zero-length-safe read probe
   could reveal counts; `E3`/`E4`/`BD` are writes/unknown and should not be probed.
9. **Battery level / charging / active connection (USB, 2.4G, BT slot)**: no command known. Only passive
   observation of unsolicited reports could reveal one.
10. **Persistence**: are writes committed to flash immediately? (No commit command exists.) Observe by re-reading
    after replug — this needs a write, so defer.
11. **Dongle pass-through**: does PID 0x2620 answer `A0`/`B2` for the paired keyboard? Probe read-only `A1` then
    `A0` on the dongle interface.
12. **Debounce unit** (UI values 0/3/7) and whether `F1` wipes pairing info.

---

## 16. The air75ctl driver and the firmware image (added after the static study above)

### 16.1 Static analysis of firmware `Air75v3_US_v1.0.16.6` (2026-11-20, no hardware touched)

Image from NuPhy's update server, sha256 `7fd339b0...`. Flash code is linked at file offset + 0x13000; the
command jump table is at 0x42c9c, indexed by command − 0x2F. Handler addresses below are file offsets.

- **`D8` bound.** The handler (0x154be) accepts `ledIndex <= 104`, one too many. The table is 104 × 3 bytes at
  RAM 0x200037bc; index 104 writes 3 bytes past it into a variable the effects read. Never send 104. A tuple
  with an index above 104 drops itself and the rest of the packet. The header offset field is ignored. The
  handler makes no EEPROM access: per-key colours are RAM only.
- **Who reads the table.** Only the `per_key` effect renderer (0xbbdc), and it reads LEDs 0..83 only. The side bar is
  drawn by a separate module with its own colour sources (a palette in flash, the custom side colour, the side
  config) and never reads the `D8` table. A `D8` write to 84..103 is stored and has no visible effect.
- **No RAM-only way to blank the side bar.** The light commands are `D1`, `D2`, `D5`, `D6`, `D8`. Every `D6`
  side field ends in an EEPROM write: brightness (field 10) and colour (14) directly, effect, speed and isRGB
  (9, 11, 12) through a 50 ms task that compares the config with a shadow copy and writes on a difference.
- **`D2`** reads the LED driver's PWM frame buffers through the LED map, i.e. the colours being output; for
  84..103 that is the live side bar. An offset above 312 reads out of bounds: keep offset + length ≤ 312.

The reachability pass does not follow register-indirect jumps, so "never reaches the EEPROM write" is as good
as a linear-sweep disassembly.

### 16.2 What the driver does differently from the app

- **Reply matching.** A reply is taken only if the command id matches and bytes 4..7 (length, offset, mode)
  repeat the request; other `0xAA` reports are skipped as late replies to an earlier chunk. Byte 2 = `0xFF` in
  a reply is treated as a rejection (seen through the dongle).
- **Queued reports.** Before each request the driver reads, without waiting, whatever is already queued on the
  handle and files it under unsolicited reports, so a reply to another process's identical request is not taken
  for its own. At most 64 unsolicited reports are kept per handle (`nuphy.EVENTS_KEPT`), oldest dropped first.
- **Timing.** Reply timeout and attempts are per call (`timeout`, `attempts`), default 1 s × 4 as in the app;
  deadlines use the monotonic clock. No session key is sent.
- **Macros read.** The pointer table is read first, then only the 56-byte chunks the stored macros reach.
- **Light block.** A colour within 6 per channel of the stored one is not written (the firmware stores HSV and
  reads back e.g. `00ff8a` for `00ff88`). For the mode the switch is not in, side brightness is sent divided by
  20 and a value that is not a multiple of 20 is refused without a write; if the read-back disagrees, the other
  spelling is tried once.
- **Tables.** A macro may not start with a delay, a delay is a whole number ≥ 0 and at most 65535 ms after
  one key step; a tap dance, toggle or SOCD slot with no real key is refused (it reads back as an empty slot).
  `MACRO`/`TD`/`TGL`/`SOCD` indexes above 31 found on the device read back as hex.

Not measured: whether firmware 1.0.16.6 sends `0xA2` / `0xD7` reports without the app's session, and the
per-packet `D8` reply latency.
