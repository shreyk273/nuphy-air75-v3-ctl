"""In-memory stand-in for the keyboard (the firmware side of its protocol)."""
import collections
import struct

from air75ctl import nuphy as nk


class FakeKeyboard:
    def __init__(self):
        factory = bytearray(8 * 196)
        factory[196 + 2 * 44:196 + 2 * 44 + 2] = b"\x7e\x13"  # DEV_RESET lives on an Fn layer, as on the real board
        self.mem = {0xB1: bytearray(factory), 0xB2: bytearray(factory), 0xC2: bytearray(4096),
                    0xD5: [bytearray(22), bytearray(22)],
                    0xE1: [bytearray([2, 0, 0, 0]), bytearray([2, 0, 0, 0])], 0xF3: bytearray([1, 5, 6, 4]),
                    0xFB: bytearray(954), 0xB8: bytearray(b"\xff" * 512), 0xBB: bytearray(b"\xff" * 128),
                    0xB5: bytearray(b"\xff" * 256)}
        self.sent, self.q = [], []
        self.fw = bytes([16, 0, 1, 0xAA, 6, 0, 0, 0])
        self.reject_side_speed = False
        self.mode = 0                    # position of the Mac/Win switch, as reported by A0
        self.side_x20 = True             # side brightness of the mode the switch is not in is stored x20
        self.inactive_color_ignored = False  # colours of the mode the switch is not in are not taken
        self.leds = bytearray(3 * 104)   # per-key colours (D8): RAM only, read back with D2
        self.d6 = []                     # (mode, offset, data) of every light-block write = flash erases
        self.silent, self.reject = set(), set()  # commands that get no reply / an 0xFF reply

    def light_len(self):
        return 22 if (self.fw[2], self.fw[1], self.fw[0], self.fw[4] | self.fw[5] << 8) >= (1, 0, 17, 6) else 17

    def drain(self):
        self.q.clear()
        return 0

    def write(self, data, report_id=0):
        self.sent.append(bytes(data))
        assert len(data) == 64 and data[0] == 0x55 and data[3] == sum(data[4:]) & 0xFF, "bad frame"
        cmd, n, off, mode = data[1], data[4], data[5] | data[6] << 8, data[7]
        r = bytearray(64)
        r[0], r[1] = 0xAA, cmd
        r[4:8] = data[4:8]
        wr = {0xB3: 0xB2, 0xC3: 0xC2, 0xD6: 0xD5, 0xE2: 0xE1, 0xF5: 0xF3, 0xFC: 0xFB, 0xB9: 0xB8, 0xBC: 0xBB, 0xB6: 0xB5}
        if cmd in self.silent:
            return
        if cmd in self.reject:
            r[2] = 0xFF
        elif cmd == 0xA0:
            r[8:16] = bytes([self.mode, 8, 4, 6, 16, 0x82, 0, 0])
        elif cmd == 0xA1:
            r[8:16] = self.fw
        elif cmd == 0xD8:
            assert n % 4 == 0 and mode in (0, 1), "bad per-key colour packet"
            for i in range(8, 8 + n, 4):
                assert data[i] < 104, "LED index past the colour table"
                self.leds[3 * data[i]:3 * data[i] + 3] = data[i + 1:i + 4]
        elif cmd == 0xD2:
            r[8:8 + n] = self.leds[off:off + n]
        elif cmd in wr:
            m = self.mem[wr[cmd]]
            m = m[mode] if isinstance(m, list) else m
            assert off + n <= len(m), "write out of range"
            payload = bytearray(data[8:8 + n])
            if cmd == 0xD6:
                # the firmware only honours a write of exactly one whole field inside its light block
                assert (off, n) in nk.Air75._LIGHT_FIELDS and off + n <= self.light_len(), f"D6 {off}+{n} is not one field"
                self.d6.append((mode, off, bytes(payload)))
                if self.reject_side_speed and off == 11:
                    payload[0] = m[11]
                if mode != self.mode and off == 10 and self.side_x20:
                    payload[0] = min(100, payload[0] * 20)
                if mode != self.mode and off in (6, 14, 18) and self.inactive_color_ignored:
                    payload[:] = m[off:off + n]
            m[off:off + n] = payload
        elif cmd in self.mem:
            m = self.mem[cmd]
            m = m[mode] if isinstance(m, list) else m
            r[8:8 + n] = m[off:off + n]
        self.q.append(bytes(r))

    def read(self, size=64, timeout_ms=0):
        return self.q.pop(0) if self.q else None

    def close(self):
        pass


def fake_air75(dev=None):
    k = nk.Air75.__new__(nk.Air75)
    k.dev, k.events, k._defaults = dev or FakeKeyboard(), collections.deque(maxlen=nk.EVENTS_KEPT), {}
    k._geometry(k.read(0xA0, 0, 8))
    fw = k.read(0xA1, 0, 8)
    k.fw = (fw[2], fw[1], fw[0], fw[4] | fw[5] << 8)
    k.light_len = 22 if k.fw >= (1, 0, 17, 6) else 17
    k.close = lambda: None
    return k
