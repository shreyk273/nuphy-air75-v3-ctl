"""Keyboard driver tests that need no hardware:  python3 -m unittest tests.test_nuphy"""
import collections
import os
import struct
import sys
import tempfile
import unittest

# always a private directory, shared by all test modules: an exported AIR75CTL_HOME is the user's real data
os.environ["AIR75CTL_HOME"] = os.environ["_AIR75CTL_TEST_HOME"] = (
    os.environ.get("_AIR75CTL_TEST_HOME") or tempfile.mkdtemp(prefix="air75ctl-test-"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from air75ctl import nuphy as nk, schema, state  # noqa: E402
from fakes import FakeKeyboard, fake_air75  # noqa: E402


def sent(k, cmd, since=0):
    return [f for f in k.dev.sent[since:] if f[1] == cmd]


class Keycodes(unittest.TestCase):
    def test_every_16_bit_code_round_trips(self):
        bad = [c for c in range(0x10000) if nk.kc_code(nk.kc_name(c)) != c]
        self.assertEqual(bad, [])

    def test_out_of_range_indexes_read_back_as_hex(self):
        self.assertEqual([nk.kc_name(c) for c in (0x771F, 0x7F1F, 0x7F5F, 0x7F9F)],
                         ["MACRO(31)", "SOCD(31)", "TD(31)", "TGL(31)"])
        self.assertEqual([nk.kc_name(c) for c in (0x7720, 0x7F20, 0x7F60, 0x7FA0, 0x7FC0)],
                         ["0x7720", "0x7F20", "0x7F60", "0x7FA0", "0x7FC0"])

    def test_snapshot_with_an_unusual_code_validates(self):
        k = fake_air75()
        k.set_key(0, nk.KEY_BY_LABEL["f5"]["matrixIndex"], 0x7FC0)
        snap = state.strip_info(state.read_device(k))
        self.assertEqual(snap["mac"]["layers"]["0"]["f5"], "0x7FC0")
        schema.validate(snap)
        self.assertEqual(schema.normalize(snap)["mac"]["layers"]["0"]["f5"], "0x7FC0")

    def test_macro_steps_round_trip_for_every_8_bit_key(self):
        for kc in range(4, 256):
            steps = nk.macro_steps([[0, 0x40, kc], [7, 0, kc]])
            self.assertEqual(nk.macro_actions(steps), [[0, 0x40, kc], [7, 0, kc]], steps)


class MacroEncoding(unittest.TestCase):
    def test_bad_delays_are_errors(self):
        for bad in (["tap:a", "delay:-50"], ["delay:50", "tap:a"], ["down:a", "delay:65536"],
                    ["down:a", "delay:40000", "delay:40000"], ["down:a", "delay:x"]):
            with self.assertRaises(ValueError, msg=bad):
                nk.macro_actions(bad)
            with self.assertRaises(schema.ValidationError, msg=bad) as e:
                schema.validate({"mac": {"macros": {"3": bad}}})
            self.assertIn("mac.macros.3", str(e.exception))
        self.assertEqual(nk.macro_actions(["down:a", "delay:65535"]), [[65535, 0x40, 4]])
        self.assertEqual(nk.canonical_macro(["down:a", "delay:5", "delay:6", "up:a"]), ["down:a", "delay:11", "up:a"])

    def test_capacity_is_495_actions(self):
        k = fake_air75()
        k.set_macros(0, {0: ["down:a"] * 495})
        self.assertEqual(len(k.macros(0)[0]), 495)
        n = len(k.dev.sent)
        with self.assertRaisesRegex(ValueError, "495"):
            k.set_macros(0, {0: ["down:a"] * 496})
        self.assertEqual(sent(k, 0xC3, n), [], "nothing written")

    def test_tap_dance_without_keys_is_refused_before_any_write(self):
        k = fake_air75()
        for args in (("KC_NO", "KC_NO", "KC_NO"), ("KC_NO", None, None), ("0x0000", "no", "KC_NO")):
            with self.assertRaises(ValueError):
                k.set_tap_dance(0, 1, *args)
        self.assertEqual(sent(k, 0xB9), [])
        k.set_tap_dance(0, 1, "KC_NO", "KC_B", None)
        self.assertEqual(k.tap_dances(0)[1]["double"], "KC_B")


class MacroRead(unittest.TestCase):
    @staticmethod
    def full(area: bytes) -> dict:
        """The parser as it was when it read the whole area."""
        ptrs = struct.unpack("<32H", area[:64])
        out = {}
        for i, p in enumerate(ptrs):
            if p < 64 or p >= 2048:
                continue
            acts, ended = [], False
            while p + 4 <= 2048:
                dl, dh, fl, kc = area[p:p + 4]
                if kc < 4 or fl & 0x3F:
                    ended = ended or (kc == 0 and fl == 0x80)
                    break
                acts.append(("down" if fl & 0x40 else "up") + ":" + nk.kc_name(kc).replace("KC_", "").lower())
                if dl | dh << 8:
                    acts.append(f"delay:{dl | dh << 8}")
                if fl & 0x80:
                    ended = True
                    break
                p += 4
            if ended and acts:
                out[i] = acts
        return out

    def areas(self):
        k = fake_air75()
        k.set_macros(0, {0: ["tap:a"] * 20, 5: ["down:b", "delay:300", "up:b"], 31: ["tap:c"] * 40})
        yield "contiguous", bytes(k.dev.mem[0xC2][:2048])
        a = bytearray(2048)                                      # other software: out of order, gaps, shared runs
        run = lambda *acts: b"".join(struct.pack("<HBB", d, f, kc) for d, f, kc in acts)
        a[1500:1512] = run((0, 0x40, 4), (9, 0, 4), (0, 0xC0, 5))
        a[200:208] = run((0, 0x40, 6), (0, 0x80, 6))
        a[2040:2048] = run((0, 0x40, 7), (0, 0x00, 7))              # runs off the end: not a macro
        a[900:904] = run((0, 0x40, 8))                              # followed by zeros: unterminated
        a[300:304] = b"\x00\x00\x80\x00"
        ptrs = [300] * 32
        ptrs[0], ptrs[1], ptrs[2], ptrs[3], ptrs[4], ptrs[5], ptrs[6] = 1500, 200, 2040, 900, 1504, 2047, 63
        a[:64] = struct.pack("<32H", *ptrs)
        yield "out of order", bytes(a)
        yield "uninitialised", b"\xff" * 2048
        yield "zeros", bytes(2048)
        yield "pointers into 0xff", struct.pack("<32H", *range(64, 2048, 62)) + b"\xff" * 1984
        yield "one long run", struct.pack("<32H", *([64] * 32)) + struct.pack("<HBB", 1, 0x40, 4) * 495 + b"\0\0\x80\0"

    def test_lazy_read_matches_full_read(self):
        for name, area in self.areas():
            for mode in (0, 1):
                k = fake_air75()
                k.dev.mem[0xC2][mode * 2048:mode * 2048 + 2048] = area
                self.assertEqual(k.macros(mode), self.full(area), name)
                self.assertEqual(k.macros(1 - mode), {}, name)

    def test_only_the_needed_chunks_are_read_once(self):
        k = fake_air75()
        k.set_macros(0, {0: ["tap:a"], 7: ["down:b", "up:b"]})
        n = len(k.dev.sent)
        k.macros(0)
        reads = [(f[5] | f[6] << 8, f[4]) for f in sent(k, 0xC2, n)]
        self.assertEqual(reads, [(0, 56), (56, 56)])
        n = len(k.dev.sent)
        k.macros(1)
        self.assertEqual([(f[5] | f[6] << 8, f[4]) for f in sent(k, 0xC2, n)], [(2048, 56), (2104, 56)])
        k.dev.mem[0xC2][:64] = struct.pack("<32H", *([2044] * 32))
        k.dev.mem[0xC2][2044:2048] = b"\x00\x00\xc0\x04"
        n = len(k.dev.sent)
        self.assertEqual(k.macros(0), {i: ["down:a"] for i in range(32)})
        self.assertEqual([(f[5] | f[6] << 8, f[4]) for f in sent(k, 0xC2, n)], [(0, 56), (56, 56), (2016, 32)])


class Transport(unittest.TestCase):
    def test_events_are_bounded_and_poll_keeps_the_deque(self):
        k = fake_air75()
        self.assertIsInstance(k.events, collections.deque)
        for i in range(1000):
            k.dev.q.append(bytes([0x00, 0xA2, i & 0xFF]).ljust(64, b"\0"))   # unsolicited, queued before a request
            k.read(0xF3, 0, 4)
        self.assertEqual(len(k.events), nk.EVENTS_KEPT)
        ev = k.poll_events(0)
        self.assertEqual((len(ev), ev[-1][2], len(k.events)), (nk.EVENTS_KEPT, 999 & 0xFF, 0))
        self.assertIsInstance(k.events, collections.deque)
        self.assertEqual(k.events.maxlen, nk.EVENTS_KEPT)

    def test_poll_returns_more_reports_than_the_bound(self):
        k = fake_air75()
        k.dev.q.extend(bytes([0xC1, 1, 2, 1]).ljust(64, b"\0") for _ in range(200))
        self.assertEqual(len(k.poll_events(0)), 200)

    def test_real_handle_starts_with_a_bounded_deque(self):
        import inspect
        self.assertIn("collections.deque(maxlen=EVENTS_KEPT)", inspect.getsource(nk.Air75.__init__))

    def test_old_identical_reply_is_not_taken(self):
        k = fake_air75()
        k.dev.mode = 1
        old = bytearray(64)                                  # reply to another process's A0, switch then on mac
        old[0], old[1], old[4] = 0xAA, 0xA0, 8
        old[8:16] = bytes([0, 8, 4, 6, 16, 0x82, 0, 0])
        k.dev.q.append(bytes(old))
        self.assertEqual(k.current_mode(), "win")

    def test_no_reply_honours_timeout_and_attempts(self):
        k = fake_air75()
        k.dev.silent.add(0xD8)
        n = len(k.dev.sent)
        with self.assertRaisesRegex(nk.NuphyError, "no reply"):
            k.set_led_colors({0: "ffffff"}, 0, timeout=0.01, attempts=2)
        self.assertEqual(len(sent(k, 0xD8, n)), 2)
        n = len(k.dev.sent)
        with self.assertRaises(nk.NuphyError):
            k._xfer(0xD8, 4, 0, 0, bytes(4), timeout=0.01)
        self.assertEqual(len(sent(k, 0xD8, n)), 4, "default number of attempts")

    def test_reject_reply(self):
        k = fake_air75()
        k.dev.reject.add(0xF3)
        with self.assertRaisesRegex(nk.NuphyError, "rejected"):
            k.sleep()
        self.assertEqual(len(sent(k, 0xF3)), 1, "not retried")

    def test_per_key_colours_stop_before_the_side_bar(self):
        k = fake_air75()
        self.assertEqual((nk.PER_KEY_LEDS, nk.LED_COUNT), (84, 104))
        k.set_led_colors({83: "010203"}, 0)
        for led in nk.SIDE_LEDS:
            with self.assertRaises(ValueError):
                k.set_led_colors({led: "ffffff"}, 0)
        self.assertEqual(len(sent(k, 0xD8)), 1)
        for idx, ok in (("83", True), ("0", True), ("esc", True), ("84", False), ("103", False), ("090", False)):
            doc = {"mac": {"lighting": {"per_key": {idx: "ff0000"}}}}
            if ok:
                schema.validate(doc)
            else:
                with self.assertRaises(schema.ValidationError, msg=idx):
                    schema.validate(doc)

    def test_per_key_colours_read_back_and_never_touch_flash(self):
        k = fake_air75()
        k.set_led_colors({i: "ffffff" for i in range(84)}, 0)
        k.set_led_colors({5: "000000"}, 0)
        live = k.live_colors()
        self.assertEqual(len(live), 104)
        self.assertEqual((live[4], live[5], live[83], live[84]), ("ffffff", "000000", "ffffff", "000000"))
        self.assertEqual(k.dev.d6, [])


class Light(unittest.TestCase):
    def test_writes_are_whole_fields_inside_the_block(self):
        k = fake_air75()
        k.set_light(0, {"backlight": {"effect": "wave", "brightness": 80, "speed": 1, "direction": 1, "rainbow": True,
                                      "color": "ff8800"},
                        "side": {"effect": "breathe", "brightness": 60, "rainbow": True, "color": "00ff00"}})
        self.assertEqual([(m, off, len(d)) for m, off, d in k.dev.d6],
                         [(0, 0, 1), (0, 1, 1), (0, 2, 1), (0, 3, 1), (0, 4, 1), (0, 6, 3), (0, 9, 1), (0, 10, 1),
                          (0, 12, 1), (0, 14, 3)])
        self.assertTrue(all(off + len(d) <= 17 for _, off, d in k.dev.d6), "firmware 1.0.16.6 has a 17-byte block")
        with self.assertRaises(AssertionError):                       # the fake refuses what the firmware ignores
            k.write(0xD6, 6, b"\xff", 0)
        with self.assertRaises(AssertionError):
            k.write(0xD6, 17, b"\x01", 0)

    def test_colour_within_rounding_is_not_rewritten(self):
        k = fake_air75()
        k.dev.mem[0xD5][0][6:9] = bytes.fromhex("00ff8a")
        k.dev.mem[0xD5][0][14:17] = bytes.fromhex("fffefd")
        rej = k.set_light(0, {"backlight": {"brightness": 90, "color": "00ff88"}, "side": {"color": "ffffff"}})
        self.assertEqual(rej, [])
        self.assertEqual(k.dev.d6, [(0, 1, b"\x5a")])
        self.assertEqual(k.light(0)["backlight"]["color"], "00ff8a")
        k.set_light(0, {"backlight": {"color": "00ff83"}})                  # 7 steps away: a real change
        self.assertEqual(k.dev.d6[1:], [(0, 6, bytes.fromhex("00ff83"))])
        self.assertTrue(state._same("00ff88", "00ff8e") and not state._same("00ff88", "00ff8f"))
        self.assertEqual(nk.COLOR_TOLERANCE, 6)

    def test_full_document_apply_writes_only_the_real_change(self):
        k = fake_air75()
        k.dev.mem[0xD5][0][6:9] = bytes.fromhex("00ff8a")
        doc = state.read_device(k)["mac"]["lighting"]
        doc["backlight"].update(color="00ff88", brightness=70)
        state.apply_device(k, {"mac": {"lighting": doc}})
        self.assertEqual(k.dev.d6, [(0, 1, bytes([70]))])

    def test_side_brightness_of_the_other_mode_is_one_write(self):
        k = fake_air75()                                               # switch on mac: win is the other mode
        n = len(k.dev.sent)
        self.assertEqual(k.set_light(1, {"side": {"brightness": 60}}), [])
        self.assertEqual(k.dev.d6, [(1, 10, b"\x03")])
        self.assertEqual(len(sent(k, 0xD5, n)), 2, "one read before, one after: no settle wait")
        self.assertEqual(k.light(1)["side"]["brightness"], 60)
        k.dev.d6.clear()
        self.assertEqual(k.set_light(0, {"side": {"brightness": 60}}), [])
        self.assertEqual(k.dev.d6, [(0, 10, b"\x3c")])
        k.dev.mode, k.dev.d6[:] = 1, []                                  # switch moved: mac is now the other mode
        self.assertEqual(k.set_light(0, {"side": {"brightness": 100}}), [])
        self.assertEqual(k.dev.d6, [(0, 10, b"\x05")])

    def test_side_brightness_not_in_steps_of_20_is_refused_without_a_write(self):
        k = fake_air75()
        self.assertEqual(k.set_light(1, {"side": {"brightness": 50, "effect": "neon"}}), ["side.brightness"])
        self.assertEqual(k.dev.d6, [(1, 9, b"\x01")])
        self.assertEqual(k.light(1)["side"]["brightness"], 0)
        k.dev.d6.clear()
        self.assertEqual(k.set_light(1, {"side": {"brightness": 0}}), [])
        self.assertEqual(k.dev.d6, [], "unchanged value: nothing sent")

    def test_side_brightness_falls_back_to_the_other_spelling(self):
        quick = lambda k: setattr(k, "_settle", lambda m, want, idx: nk.Air75._settle(k, m, want, idx, timeout=0.05))
        k = fake_air75()
        quick(k)
        k.dev.side_x20 = False                                           # a firmware without the quirk
        self.assertEqual(k.set_light(1, {"side": {"brightness": 60}}), [])
        self.assertEqual(k.dev.d6, [(1, 10, b"\x03"), (1, 10, b"\x3c")])
        self.assertEqual(k.light(1)["side"]["brightness"], 60)
        k = fake_air75()                                                  # quirk present but the mode read was wrong
        quick(k)
        k.current_mode = lambda: "win"
        self.assertEqual(k.set_light(1, {"side": {"brightness": 60}}), [])
        self.assertEqual(k.dev.d6, [(1, 10, b"\x3c"), (1, 10, b"\x03")])
        self.assertEqual(k.light(1)["side"]["brightness"], 60)

    def test_colour_not_taken_for_the_other_mode_is_reported(self):
        k = fake_air75()
        k.dev.inactive_color_ignored = True
        self.assertEqual(k.set_light(1, {"backlight": {"color": "ff0000"}, "side": {"color": "00ff00"}}),
                         ["backlight.color", "side.color"])
        self.assertEqual(k.set_light(0, {"backlight": {"color": "ff0000"}}), [])

    def test_old_firmware_block_is_17_bytes(self):
        k = fake_air75()
        self.assertEqual((k.light_len, k.dev.light_len()), (17, 17))
        k.dev.mem[0xD5][0][17:22] = b"\x07" * 5                           # must never be read as, or written to, shape
        k.set_light(0, {"backlight": {"brightness": 10}})
        self.assertEqual(k.dev.d6, [(0, 1, b"\x0a")])
        dev = FakeKeyboard()
        dev.fw = bytes([17, 0, 1, 0xAA, 6, 0, 0, 0])
        k2 = fake_air75(dev)
        k2.set_light(0, {"shape": {"shape": "moon", "color": "ff0000", "speed": 1}})
        self.assertEqual([(off, len(d)) for _, off, d in dev.d6], [(17, 1), (18, 3), (21, 1)])


if __name__ == "__main__":
    unittest.main()
