"""NuPhy Air75 V3 driver (NuPhyIO 2.0 "self-dev" protocol).

64-byte reports on the vendor HID interface:
  request  55 cmd 00 cksum len offLo offHi mode payload...
  reply    AA cmd .. .. .. .. .. .. payload...
Protocol source: docs/nuphy-protocol.md. Every command used here was then
verified against the physical keyboard.
"""
from __future__ import annotations

import collections
import json
import os
import struct
import time

from . import hid

VID, PID_WIRED, PID_DONGLE = 0x19F5, 0x1028, 0x2620
with open(os.path.join(os.path.dirname(__file__), "data", "nuphy_air75v3.json")) as _f:
    _DATA = json.load(_f)

# Never sent: 0xEF reboots into the bootloader, 0xEE changes the session key,
# E3/E4/BD have unknown layouts. Anything not listed in READ/WRITE is refused.
READ = {0xA0, 0xA1, 0xB1, 0xB2, 0xB5, 0xB8, 0xBB, 0xC2, 0xD1, 0xD2, 0xD5, 0xE1, 0xF3, 0xFA, 0xFB, 0xFD, 0x2F}
WRITE = {0xB3, 0xB4, 0xB6, 0xB9, 0xBC, 0xC1, 0xC3, 0xD6, 0xD8, 0xE2, 0xF5, 0xFC, 0xFE}
DESTRUCTIVE = {0xF1, 0xB7, 0xBA}  # factory reset / wipe tables: only with force=True

# Keycodes that reboot, wipe, or enter test modes; refused in keymaps unless forced.
DANGEROUS_KEYCODES = {0x7E00, 0x7C00, 0x7C01, 0x7C03, 0x7E13, 0x7E22, 0x7E23, 0x7E24, 0x7E25, 0x7E26}

MODES = ("mac", "win")
BACKLIGHT = {0: "custom_legacy", 1: "ray", 2: "stair", 3: "static", 4: "breath", 5: "flower", 6: "wave",
             7: "updown_wave", 8: "spout", 9: "galaxy", 10: "rotation", 11: "ripple", 12: "point",
             13: "grid", 14: "time", 15: "rain", 16: "ribbon", 17: "gaming", 18: "identify",
             19: "windmill", 20: "diagonal", 21: "per_key", 22: "shape"}
BACKLIGHT_R = {v: k for k, v in BACKLIGHT.items()}
SIDE = {0: "time", 1: "neon", 2: "static", 3: "breathe", 4: "rhythm"}
SIDE_R = {v: k for k, v in SIDE.items()}
SHAPES = ["heart", "smiley", "crying", "butterfly", "moon", "arrow_right", "arrow_left", "clover"]
DEBOUNCE = {1: "low", 2: "medium", 3: "high"}
DEBOUNCE_R = {v: k for k, v in DEBOUNCE.items()}

# ---- keycodes ---------------------------------------------------------------
KC = dict(_DATA["keycodes"])
KC_R: dict[int, str] = {}
for _n, _c in KC.items():
    if _c not in KC_R or (0x7E00 <= _c <= 0x7E5F and not _n.startswith("QK_")):
        KC_R[_c] = _n


def kc_name(code: int) -> str:
    if 0x5220 <= code <= 0x523F:
        return f"MO({code & 0x1F})"
    # Only the indexes kc_code accepts (0..31) get a name; anything else reads back as hex,
    # so every name this returns can be written again.
    if code >> 8 == 0x77 and code & 0xFF <= 31:
        return f"MACRO({code & 0xFF})"
    if code >> 8 == 0x7F and code & 0x3F <= 31 and code & 0xFF < 192:
        i = code & 0xFF
        return f"SOCD({i})" if i < 64 else f"TD({i - 64})" if i < 128 else f"TGL({i - 128})"
    return KC_R.get(code, f"0x{code:04X}")


def kc_code(name) -> int:
    if not isinstance(name, str):
        raise ValueError(f"keycode must be a name such as KC_A or KC_1, not {name!r}")
    s = name.strip()
    up = s.upper()
    for pre, base, off in (("MO(", 0x5220, 0), ("MACRO(", 0x7700, 0), ("SOCD(", 0x7F00, 0),
                           ("TD(", 0x7F00, 64), ("TGL(", 0x7F00, 128)):
        if up.startswith(pre) and up.endswith(")"):
            n = int(up[len(pre):-1])
            if not 0 <= n <= 31:
                raise ValueError(f"{name}: index must be 0..31")
            return base | (n + off)
    if up.startswith("0X"):
        v = int(up, 16)
        if not 0 <= v <= 0xFFFF:
            raise ValueError(f"{name}: keycodes are 16-bit")
        return v
    for cand in (s, up, "KC_" + up):
        if cand in KC:
            return KC[cand]
    raise ValueError(f"unknown keycode {name!r}")


KEYS = _DATA["keys"]                      # physical keys: keyPos, keyCode (legend), x, y, matrixIndex, led
LED_COUNT = _DATA["led_count"]
SIDE_LEDS = _DATA["side_leds"]
# Per-key colours (command D8) are only sent for the key LEDs 0..83. Firmware 1.0.16.6 (static
# analysis, 2026-11-20): the per_key renderer reads only LEDs 0..83 of the D8 table and the side
# bar is drawn from elsewhere, so D8 on 84..103 shows nothing; the handler also accepts index 104,
# which lands 3 bytes past the table in an effect variable. Do not raise this.
PER_KEY_LEDS = min(SIDE_LEDS)
# The firmware stores colours as HSV and reads back e.g. 00ff8a for 00ff88: channels this close are equal.
COLOR_TOLERANCE = 6
EVENTS_KEPT = 64                          # unsolicited reports kept on a handle (oldest dropped first)


def same_color(a, b) -> bool:
    return all(abs(x - y) <= COLOR_TOLERANCE for x, y in zip(a, b))


_RENAME = {"fn_win_area_screenshot": "screenshot", "lsft": "lshift", "rsft": "rshift", "lctl": "lctrl",
           "rctl": "rctrl", "lgui": "lcmd", "fn1": "fn", "caps_lock": "capslock"}
_KNOB = {15: "knob_ccw", 16: "knob_press", 17: "knob_cw"}  # by keyPos


def _label(k) -> str:
    if k["keyPos"] in _KNOB:
        return _KNOB[k["keyPos"]]
    base = k["keyCode"].replace("KC_", "").lower()
    return _RENAME.get(base, base)


KEY_BY_LABEL = {_label(k): k for k in KEYS}   # 86 physical positions (83 keys + knob press / cw / ccw)
assert len(KEY_BY_LABEL) == len(KEYS), "duplicate key labels"
LABEL_BY_MATRIX = {k["matrixIndex"]: lbl for lbl, k in KEY_BY_LABEL.items()}


class NuphyError(Exception):
    pass


def macro_actions(steps: list) -> list[list[int]]:
    """Keyboard macro steps -> [delay_after_ms, flags, keycode] actions."""
    acts: list[list[int]] = []
    for st in steps:
        op, _, arg = st.partition(":")
        if op == "delay":
            ms = int(arg)
            if ms < 0:
                raise ValueError(f"macro step {st!r}: a delay cannot be negative")
            if not acts:
                raise ValueError(f"macro step {st!r}: a delay must follow a key step")
            if acts[-1][0] + ms > 0xFFFF:
                raise ValueError(f"macro step {st!r}: the delay after one key step is at most 65535 ms")
            acts[-1][0] += ms
            continue
        kc = kc_code(arg)
        if not 4 <= kc <= 0xFF:
            raise ValueError(f"macro key {arg!r} must be an 8-bit keycode")
        if op == "tap":
            acts += [[10, 0x40, kc], [10, 0x00, kc]]
        elif op in ("down", "up"):
            acts.append([0, 0x40 if op == "down" else 0, kc])
        else:
            raise ValueError(f"unknown macro step {st!r}")
    return acts


def macro_steps(acts: list[list[int]]) -> list[str]:
    out = []
    for d, f, kc in acts:
        out.append(("down" if f & 0x40 else "up") + ":" + kc_name(kc).replace("KC_", "").lower())
        if d:
            out.append(f"delay:{d}")
    return out


def canonical_macro(steps: list) -> list[str]:
    """The step list the keyboard reads back for these steps (tap:c -> down:c delay:10 up:c delay:10)."""
    return macro_steps(macro_actions(steps))


def _rgb(c) -> bytes:
    return bytes.fromhex(c.lstrip("#")) if isinstance(c, str) else bytes(c)


class Air75:
    # Reply wait per packet and tries per packet for reads and RAM-only writes. A caller may open the
    # keyboard with shorter values; flash writes (write()) always use these defaults.
    timeout, attempts = 1.0, 4

    def __init__(self, pid: int = PID_WIRED, timeout: float | None = None, attempts: int | None = None):
        infos = [i for i in hid.enumerate(VID, pid) if i.usage_page == 1 and i.usage == 0]
        if not infos:
            if pid == PID_WIRED and hid.enumerate(VID, PID_DONGLE):
                raise NuphyError("keyboard is not on USB (only its 2.4G dongle is connected); "
                                 "configuration needs the USB cable")
            raise NuphyError(f"NuPhy keyboard 19f5:{pid:04x} not connected")
        self.dev = hid.Device(infos[0])
        if timeout is not None:
            self.timeout = timeout
        if attempts is not None:
            self.attempts = attempts
        self.events: collections.deque[bytes] = collections.deque(maxlen=EVENTS_KEPT)
        self._defaults: dict[int, list[int]] = {}
        try:
            self.dev.drain()
            self._geometry(self.read(0xA0, 0, 8))
            fw = self.read(0xA1, 0, 8)
            self.fw = (fw[2], fw[1], fw[0], (fw[4] | fw[5] << 8) if fw[3] == 0xAA else 0)
            # the light block grew from 17 to 22 bytes (shape fields) in firmware 1.0.17.6
            self.light_len = 22 if self.fw >= (1, 0, 17, 6) else 17
        except Exception:
            self.dev.close()
            raise

    def _geometry(self, b: bytes):
        self.layer_count, self.layers_per_mode, self.rows, self.cols = b[1], b[2], b[3], b[4]
        self.extra = b[5] & 0x7F if b[5] & 0x80 else 2
        if (self.layer_count, self.layers_per_mode, self.rows, self.cols, self.extra) != (8, 4, 6, 16, 2) or b[0] > 1:
            raise NuphyError("unexpected reply to the geometry query (not an Air75 V3, or the vendor app left "
                             "a session key active: unplug and replug the keyboard)")
        self.slots = self.rows * self.cols + self.extra
        self.layer_size = 2 * self.slots

    def close(self):
        self.dev.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # ---- transport --------------------------------------------------------
    def _xfer(self, cmd: int, length: int, offset: int, mode: int, payload: bytes = b"",
              timeout: float | None = None, force: bool = False, attempts: int | None = None) -> bytes:
        timeout = self.timeout if timeout is None else timeout
        attempts = self.attempts if attempts is None else attempts
        if cmd not in READ and cmd not in WRITE and not (force and cmd in DESTRUCTIVE):
            raise NuphyError(f"refused: command 0x{cmd:02X} is not allowed")
        p = bytearray(64)
        p[0], p[1], p[4], p[5], p[6], p[7] = 0x55, cmd, length & 0xFF, offset & 0xFF, offset >> 8, mode
        p[8:8 + len(payload)] = payload
        p[3] = sum(p[4:]) & 0xFF
        # Reports already queued on this handle are older than the request: the system hands every
        # open handle a copy of each report, so a reply to another process's identical request could
        # otherwise be taken for ours. One non-blocking read when the queue is empty.
        for _ in range(EVENTS_KEPT):
            r = self.dev.read(64, 0)
            if r is None:
                break
            self.events.append(r)
        for attempt in range(attempts):
            self.dev.write(bytes(p))
            end = time.monotonic() + timeout
            while (left := end - time.monotonic()) > 0:
                r = self.dev.read(64, max(1, min(100, int(left * 1000))))
                if r is None:
                    continue
                if r[0] == 0xAA and r[1] == cmd:
                    if bytes(r[4:8]) != bytes(p[4:8]) and r[2] != 0xFF:
                        continue  # late reply to an earlier chunk
                    if r[2] == 0xFF:
                        raise NuphyError(f"device rejected 0x{cmd:02X} (the dongle does not relay "
                                         "configuration; connect the keyboard by USB cable)")
                    return r
                self.events.append(r)
        raise NuphyError(f"no reply to 0x{cmd:02X}")

    def read(self, cmd: int, offset: int, length: int, mode: int = 0, chunk: int = 56,
             timeout: float | None = None, attempts: int | None = None) -> bytes:
        out = b""
        while len(out) < length:
            n = min(chunk, length - len(out))
            out += self._xfer(cmd, n, offset + len(out), mode, timeout=timeout, attempts=attempts)[8:8 + n]
        return out

    def write(self, cmd: int, offset: int, data: bytes, mode: int = 0, force: bool = False):
        data = bytes(data)
        if not data:
            self._xfer(cmd, 0, offset, mode, force=force, timeout=Air75.timeout, attempts=Air75.attempts)
        for i in range(0, len(data), 56):
            c = data[i:i + 56]
            self._xfer(cmd, len(c), offset + i, mode, c, force=force, timeout=Air75.timeout, attempts=Air75.attempts)

    def poll_events(self, seconds: float = 0.0) -> list[bytes]:
        ev = list(self.events)
        self.events.clear()
        end = time.monotonic() + seconds
        while True:
            r = self.dev.read(64, 20)
            if r is not None:
                ev.append(r)
            elif time.monotonic() >= end:
                break
        return ev

    # ---- info -------------------------------------------------------------
    def firmware(self) -> str:
        return ".".join(map(str, self.fw))

    def current_mode(self) -> str:
        return MODES[self.read(0xA0, 0, 8)[0]]

    # ---- keymap -----------------------------------------------------------
    def _layer(self, cmd: int, layer: int) -> list[int]:
        raw = self.read(cmd, layer * self.layer_size, self.layer_size)
        return list(struct.unpack(f">{self.slots}H", raw))

    def default_layer(self, layer: int) -> list[int]:
        return self._layer(0xB1, layer)

    def layer(self, layer: int) -> list[int]:
        return self._layer(0xB2, layer)

    def set_key(self, layer: int, matrix_index: int, code: int, force: bool = False):
        if not (0 <= layer < self.layer_count and 0 <= matrix_index < self.slots):
            raise ValueError("layer/matrix index out of range")
        if not 0 <= code <= 0xFFFF:
            raise ValueError("keycode out of range")
        if code in DANGEROUS_KEYCODES and not force and self.factory_layer(layer)[matrix_index] != code:
            raise NuphyError(f"refused: keycode {kc_name(code)} reboots/wipes the keyboard "
                             "(only allowed where the factory keymap already has it)")
        self.write(0xB3, layer * self.layer_size + 2 * matrix_index, struct.pack(">H", code))

    def factory_layer(self, layer: int) -> list[int]:
        if layer not in self._defaults:
            self._defaults[layer] = self.default_layer(layer)
        return self._defaults[layer]

    def restore_layer(self, layer: int):
        self.write(0xB4, layer, b"\x00")

    # ---- lighting ---------------------------------------------------------
    def light_raw(self, mode: int = 0) -> bytes:
        return self.read(0xD5, 0, self.light_len, mode).ljust(22, b"\0")

    def light(self, mode: int = 0) -> dict:
        b = self.light_raw(mode)
        return {
            "backlight": {"effect": BACKLIGHT.get(b[0], str(b[0])), "brightness": b[1], "speed": 4 - b[2],
                          "direction": b[3], "rainbow": bool(b[4]), "color": b[6:9].hex()},
            "side": {"effect": SIDE.get(b[9], str(b[9])), "brightness": b[10], "speed": 4 - b[11],
                     "rainbow": bool(b[12]), "color": b[14:17].hex()},
            **({"shape": {"shape": SHAPES[b[17] & 7], "color": b[18:21].hex(), "speed": 4 - b[21]}}
               if self.light_len >= 22 else {}),
        }

    def set_light(self, mode: int, desired: dict) -> list[str]:
        """Write lighting fields; returns the names of fields the firmware did not accept."""
        b = bytearray(self.light_raw(mode))
        old = bytes(b)
        bl, sd, sh = desired.get("backlight", {}), desired.get("side", {}), desired.get("shape", {})
        if self.light_len < 22 and (sh or bl.get("effect") == "shape"):
            raise NuphyError("shape lighting needs keyboard firmware 1.0.17.6 or later")
        if mode not in (0, 1):
            raise ValueError("mode 0 or 1")
        if "effect" in bl: b[0] = BACKLIGHT_R[bl["effect"]]
        if "brightness" in bl: b[1] = max(0, min(100, bl["brightness"]))
        if "speed" in bl: b[2] = 4 - max(0, min(4, bl["speed"]))
        if "direction" in bl: b[3] = int(bl["direction"]) & 1
        if "rainbow" in bl: b[4] = int(bool(bl["rainbow"]))
        if "color" in bl: b[6:9] = _rgb(bl["color"])
        if "effect" in sd: b[9] = SIDE_R[sd["effect"]]
        if "brightness" in sd: b[10] = max(0, min(100, sd["brightness"]))
        if "speed" in sd: b[11] = 4 - max(0, min(4, sd["speed"]))
        if "rainbow" in sd: b[12] = int(bool(sd["rainbow"]))
        if "color" in sd: b[14:17] = _rgb(sd["color"])
        if "shape" in sh: b[17] = SHAPES.index(sh["shape"])
        if "color" in sh: b[18:21] = _rgb(sh["color"])
        if "speed" in sh: b[21] = 4 - max(0, min(4, sh["speed"]))
        for lo in (6, 14, 18):  # a colour within the firmware's HSV rounding is the same colour: no write
            if same_color(b[lo:lo + 3], old[lo:lo + 3]):
                b[lo:lo + 3] = old[lo:lo + 3]
        send, bad = bytearray(b), []
        if b[10] != old[10] and MODES[mode] != self.current_mode():
            # For the mode the switch is not in, the firmware multiplies side brightness by 20.
            if b[10] % 20:
                b[10] = send[10] = old[10]
                bad.append("side.brightness")
            else:
                send[10] = b[10] // 20
        want = bytes(b)
        self._write_light(mode, old, want, send)
        # The firmware applies lighting writes asynchronously, so poll the readback.
        fields = {0: "backlight.effect", 1: "backlight.brightness", 2: "backlight.speed", 3: "backlight.direction",
                  4: "backlight.rainbow", 9: "side.effect", 10: "side.brightness", 11: "side.speed", 12: "side.rainbow",
                  17: "shape.shape", 21: "shape.speed"}
        changed = [i for i in fields if want[i] != old[i]]
        got = self._settle(mode, want, changed)
        if 10 in changed and got[10] != want[10]:
            # Not taken: the switch position was not what was read, so try the other spelling once.
            other = want[10] if send[10] != want[10] else want[10] // 20 if want[10] % 20 == 0 else send[10]
            if other != send[10]:
                self.write(0xD6, 10, bytes([other]), mode)
                got = self._settle(mode, want, changed)
        bad += [fields[i] for i in changed if got[i] != want[i]]
        for name, lo, flag in (("backlight.color", 6, 4), ("side.color", 14, 12)):
            if want[lo:lo + 3] != old[lo:lo + 3] and not want[flag] and not same_color(got[lo:lo + 3], want[lo:lo + 3]):
                bad.append(name)  # seen for the mode the switch is not in: colour is not taken
        return bad

    # (offset, length) of each field in the light block. The firmware only honours a write
    # that starts at a field's first byte and covers the whole field (a colour is one field).
    _LIGHT_FIELDS = [(0, 1), (1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 3), (9, 1), (10, 1), (11, 1), (12, 1),
                     (13, 1), (14, 3), (17, 1), (18, 3), (21, 1)]

    def _write_light(self, mode: int, old: bytes, new: bytes, send: bytes | None = None):
        """Write each field that differs between old and new; `send` holds the bytes to put on the wire
        where they differ from the value that will read back."""
        for off, n in self._LIGHT_FIELDS:
            if off + n <= self.light_len and new[off:off + n] != old[off:off + n]:
                self.write(0xD6, off, bytes((send or new)[off:off + n]), mode)

    def _settle(self, mode: int, want: bytes, idx: list[int], timeout: float = 1.2) -> bytes:
        end = time.monotonic() + timeout
        while True:
            got = self.light_raw(mode)
            if all(got[i] == want[i] for i in idx) or time.monotonic() > end:
                return got
            time.sleep(0.1)

    def set_led_colors(self, colors: dict[int, object], mode: int = 0, timeout: float | None = None,
                       attempts: int | None = None):
        """Per-key colours {led_index: rgb}; shown when backlight effect is 'per_key'. RAM only.
        timeout / attempts: reply wait per packet and how often a packet is sent before giving up."""
        if mode not in (0, 1):
            raise ValueError("mode 0 or 1")
        for led, c in colors.items():
            if not (isinstance(led, int) and 0 <= led < PER_KEY_LEDS) or len(_rgb(c)) != 3:
                raise ValueError(f"per-key colour needs LED 0..{PER_KEY_LEDS - 1} and rrggbb (got {led!r}: {c!r})")
        data = b"".join(bytes([led]) + _rgb(c) for led, c in colors.items())
        for i in range(0, len(data), 56):
            c = data[i:i + 56]
            self._xfer(0xD8, len(c), i, mode, c, timeout=timeout, attempts=attempts)

    def live_colors(self) -> list[str]:
        """The colours the LEDs are showing now (D2, read only)."""
        raw = self.read(0xD2, 0, 3 * LED_COUNT, chunk=54)
        return [raw[i:i + 3].hex() for i in range(0, len(raw), 3)]

    # ---- settings ---------------------------------------------------------
    def func(self, mode: int = 0) -> dict:
        b = self.read(0xE1, 0, 4, mode)
        return {"debounce": DEBOUNCE.get(b[0], str(b[0])), "disable_win_key": bool(b[1]),
                "disable_alt_f4": bool(b[2]), "disable_alt_tab": bool(b[3])}

    def set_func(self, mode: int, **kw):
        idx = {"debounce": 0, "disable_win_key": 1, "disable_alt_f4": 2, "disable_alt_tab": 3}
        for k, v in kw.items():
            self.write(0xE2, idx[k], bytes([DEBOUNCE_R[v] if k == "debounce" else int(bool(v))]), mode)

    def sleep(self) -> dict:
        b = self.read(0xF3, 0, 4)
        return {"enabled": bool(b[0]), "light_off_minutes": b[1], "deep_sleep_minutes": b[2]}

    def set_sleep(self, enabled=None, light_off_minutes=None, deep_sleep_minutes=None):
        b = bytearray(self.read(0xF3, 0, 4))
        if enabled is not None: b[0] = int(bool(enabled))
        for i, v in ((1, light_off_minutes), (2, deep_sleep_minutes)):
            if v is not None:
                if not 0 <= v <= 127:
                    raise ValueError("minutes 0..127")
                b[i] = v
        self.write(0xF5, 0, bytes(b))

    def mode_name(self, mode: int) -> str:
        raw = self.read(0xFB, 56 * mode, 56).split(b"\0")[0]
        return "" if raw[:1] == b"\xff" else raw.decode("utf-8", "replace")

    def set_mode_name(self, mode: int, name: str):
        self.write(0xFC, 56 * mode, name.encode()[:55].ljust(56, b"\0"))

    # ---- macros -----------------------------------------------------------
    def macros(self, mode: int = 0) -> dict[int, list]:
        # Only the pointer table and the runs it points at are read, in the 56-byte chunks a full
        # read would use; each chunk is fetched once.
        area, have = bytearray(2048), set()

        def need(lo: int, hi: int):
            for c in range(lo // 56, (hi - 1) // 56 + 1):
                if c not in have:
                    n = min(56, 2048 - 56 * c)
                    area[56 * c:56 * c + n] = self.read(0xC2, mode * 2048 + 56 * c, n)
                    have.add(c)

        need(0, 64)
        ptrs = struct.unpack("<32H", area[:64])
        out = {}
        for i, p in enumerate(ptrs):
            if p < 64 or p >= 2048:
                continue
            acts, ended = [], False
            while p + 4 <= 2048:
                need(p, p + 4)
                dl, dh, fl, kc = area[p:p + 4]
                if kc < 4 or fl & 0x3F:  # end marker, or space that was never initialised
                    ended = ended or (kc == 0 and fl == 0x80)
                    break
                acts.append(("down" if fl & 0x40 else "up") + ":" + kc_name(kc).replace("KC_", "").lower())
                if dl | dh << 8:
                    acts.append(f"delay:{dl | dh << 8}")
                if fl & 0x80:
                    ended = True
                    break
                p += 4
            if not ended:
                continue  # unterminated run = leftover bytes, not a macro
            if acts:
                out[i] = acts
        return out

    def set_macros(self, mode: int, macros: dict[int, list]):
        """Replace all macros of a mode. Steps: 'down:a', 'up:a', 'tap:a', 'delay:50'."""
        ptrs, body = [0] * 32, bytearray()
        for mid, steps in macros.items():
            if not 0 <= int(mid) <= 31:
                raise ValueError("macro slot 0..31")
            acts = macro_actions(steps)
            if not acts:
                continue
            acts[-1][1] |= 0x80
            ptrs[int(mid)] = 64 + len(body)
            for d, f, k in acts:
                body += struct.pack("<HBB", d, f, k)
        if 64 + len(body) + 4 > 2048:
            raise ValueError("macros exceed 495 actions")
        end = 64 + len(body)
        body += b"\x00\x00\x80\x00"
        ptrs = [p or end for p in ptrs]
        area = (struct.pack("<32H", *ptrs) + body).ljust(2048, b"\0")
        old = self.read(0xC2, mode * 2048, 2048)
        for i in range(0, 2048, 56):
            if area[i:i + 56] != old[i:i + 56]:
                self.write(0xC3, mode * 2048 + i, area[i:i + 56])

    # ---- advanced keys: tap dance TD(n), toggle TGL(n), SOCD(n); 32 slots each per mode ----
    def tap_dances(self, mode: int) -> dict[int, dict]:
        raw = self.read(0xB8, mode * 256, 256)
        out = {}
        for i in range(32):
            t, d, h, ms = struct.unpack(">HHHH", raw[8 * i:8 * i + 8])
            if (t, d, h) != (0xFFFF,) * 3 and (t, d, h) != (0, 0, 0):
                out[i] = {"tap": kc_name(t), "double": kc_name(d), "hold": kc_name(h), "delay_ms": ms}
        return out

    def set_tap_dance(self, mode: int, idx: int, tap=None, double=None, hold=None, delay_ms: int = 200):
        if not 0 <= idx < 32:
            raise ValueError("tap dance slot 0..31")
        if tap is None:
            rec = b"\xff" * 8
        else:
            codes = [self._safe(kc_code(x or "KC_NO")) for x in (tap, double, hold)]
            if not any(codes):  # reads back as an empty slot, so it would be written again on every apply
                raise ValueError("tap dance needs at least one key (set the slot to null to delete it)")
            rec = struct.pack(">HHHH", *codes, delay_ms)
        self.write(0xB9, mode * 256 + 8 * idx, rec)

    def toggles(self, mode: int) -> dict[int, str]:
        raw = self.read(0xBB, mode * 64, 64)
        vals = struct.unpack(">32H", raw)
        return {i: kc_name(v) for i, v in enumerate(vals) if v not in (0xFFFF, 0)}

    def set_toggle(self, mode: int, idx: int, key=None):
        if not 0 <= idx < 32:
            raise ValueError("toggle slot 0..31")
        self.write(0xBC, mode * 64 + 2 * idx, struct.pack(">H", 0xFFFF if key is None else self._safe(kc_code(key))))

    def socds(self, mode: int) -> dict[int, dict]:
        raw = self.read(0xB5, mode * 128, 128)
        out = {}
        for i in range(32):
            kc, partner, flag = struct.unpack(">HBB", raw[4 * i:4 * i + 4])
            if kc not in (0xFFFF, 0):
                out[i] = {"key": kc_name(kc), "partner": partner, "flag": flag}
        return out

    def set_socd(self, mode: int, idx: int, key=None, partner: int = 0, flag: int = 0):
        if not 0 <= idx < 32:
            raise ValueError("socd slot 0..31")
        rec = b"\xff" * 4 if key is None else struct.pack(">HBB", self._safe(kc_code(key)), partner, flag)
        self.write(0xB6, mode * 128 + 4 * idx, rec)

    @staticmethod
    def _safe(code: int) -> int:
        if code in DANGEROUS_KEYCODES:
            raise NuphyError(f"refused: keycode {kc_name(code)} reboots/wipes the keyboard")
        return code

    def key_stream(self, on: bool):
        self.write(0xC1, 0, bytes([int(on)]))

    def watch_keys(self, seconds: float = 5.0) -> list[dict]:
        """Report physical key presses (matrix position and our key label) for a while."""
        self.key_stream(True)
        try:
            out = []
            for r in self.poll_events(seconds):
                if r[0] == 0xC1 or (r[0] != 0xAA and r[1] == 0xC1):
                    row, col, pressed = (r[1], r[2], r[3]) if r[0] == 0xC1 else (r[8], r[9], r[10])
                    idx = row * self.cols + col
                    out.append({"key": LABEL_BY_MATRIX.get(idx, f"matrix{idx}"), "row": row, "col": col,
                                "pressed": bool(pressed), "raw": r[:12].hex()})
                else:
                    out.append({"raw": r[:12].hex()})
            return out
        finally:
            self.key_stream(False)

    def factory_reset(self, confirm: str = ""):
        if confirm != "ERASE":
            raise NuphyError("factory_reset requires confirm='ERASE'")
        self.write(0xF1, 0, b"", force=True)
