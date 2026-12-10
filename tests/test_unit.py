"""Unit tests that need no hardware:  python3 -m unittest discover tests"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest

# always a private directory, shared by all test modules: an exported AIR75CTL_HOME is the user's real data
os.environ["AIR75CTL_HOME"] = os.environ["_AIR75CTL_TEST_HOME"] = (
    os.environ.get("_AIR75CTL_TEST_HOME") or tempfile.mkdtemp(prefix="air75ctl-test-"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from air75ctl import nuphy as nk, paths, schema, state  # noqa: E402
from air75ctl.mcp import unflatten  # noqa: E402
from fakes import FakeKeyboard, fake_air75  # noqa: E402


class Macros(unittest.TestCase):
    def test_keyboard_macro_canonical(self):
        self.assertEqual(nk.canonical_macro(["tap:c"]), ["down:c", "delay:10", "up:c", "delay:10"])
        c = nk.canonical_macro(["down:LEFT_GUI", "delay:17", "down:space", "up:kc_left_gui"])
        self.assertEqual(c, ["down:left_gui", "delay:17", "down:space", "up:left_gui"])
        self.assertEqual(nk.canonical_macro(c), c)
        for bad in (["down:MO(1)"], ["explode:a"], ["down:nosuchkey"], ["down:no"]):
            with self.assertRaises(ValueError):
                nk.macro_actions(bad)



class Keycodes(unittest.TestCase):
    def test_names(self):
        for name, code in [("KC_A", 4), ("MO(1)", 0x5221), ("MACRO(3)", 0x7703), ("TD(1)", 0x7F41), ("TGL(2)", 0x7F82),
                           ("SOCD(5)", 0x7F05), ("LNK_BLE1", 0x7E03), ("KC_TRANSPARENT", 1), ("0x1234", 0x1234)]:
            self.assertEqual(nk.kc_code(name), code, name)
            self.assertEqual(nk.kc_code(nk.kc_name(code)), code, name)
        self.assertEqual(nk.kc_code("a"), 4)
        self.assertEqual(nk.kc_name(nk.kc_code("esc")), "KC_ESCAPE")

    def test_rejects(self):
        for bad in ["KC_NOPE", 1, 4, 70000, None, "0x12345", "MO(-1)", "MO(32)", "MACRO(256)", "TD(64)", "TD(200)", "TGL(128)", "MO(x)"]:
            with self.assertRaises(ValueError, msg=repr(bad)):
                nk.kc_code(bad)

    def test_every_code_name_roundtrips(self):
        for code in set(nk.KC.values()):
            self.assertEqual(nk.kc_code(nk.kc_name(code)), code)

    def test_layout(self):
        self.assertEqual(len(nk.KEYS), 86)
        self.assertEqual(len(nk.KEY_BY_LABEL), 86)
        idx = [k["matrixIndex"] for k in nk.KEYS]
        self.assertEqual(len(set(idx)), 86)
        self.assertTrue(all(0 <= i < 98 for i in idx))
        self.assertTrue(all(0 <= k["led"] < 84 for k in nk.KEYS if k["led"] is not None))
        for lbl in ("esc", "capslock", "lshift", "fn", "knob_cw", "knob_ccw", "knob_press", "space"):
            self.assertIn(lbl, nk.KEY_BY_LABEL)


class NuphyProtocol(unittest.TestCase):
    def test_geometry_and_firmware(self):
        k = fake_air75()
        self.assertEqual((k.slots, k.layer_size, k.light_len), (98, 196, 17))
        self.assertEqual(k.firmware(), "1.0.16.6")

    def test_bad_geometry_is_refused(self):
        k = nk.Air75.__new__(nk.Air75)
        with self.assertRaises(nk.NuphyError):
            k._geometry(bytes([0x37, 0x99, 4, 6, 16, 0x82, 0, 0]))

    def test_frame(self):
        k = fake_air75()
        k.set_key(5, 97, 0x7703)
        f = k.dev.sent[-1]
        off = 5 * 196 + 2 * 97
        self.assertEqual((f[0], f[1], f[2], f[4], f[5] | f[6] << 8, f[7]), (0x55, 0xB3, 0, 2, off, 0))
        self.assertEqual(f[8:10], b"\x77\x03")
        self.assertEqual(k.layer(5)[97], 0x7703)

    def test_chunked_read_and_stale_reply(self):
        k = fake_air75()
        k.dev.mem[0xC2][:200] = bytes(range(200))
        stale = bytearray(64)
        stale[0], stale[1], stale[4], stale[5] = 0xAA, 0xC2, 56, 99       # a late reply for a different offset
        k.dev.q.append(bytes(stale))
        self.assertEqual(k.read(0xC2, 0, 200), bytes(range(200)))

    def test_blocked_commands(self):
        k = fake_air75()
        for cmd in (0xEF, 0xEE, 0xF1, 0xE3, 0xE4, 0xBD, 0x00, 0x80):
            with self.assertRaises(nk.NuphyError):
                k._xfer(cmd, 0, 0, 0)
        with self.assertRaises(nk.NuphyError):
            k.factory_reset()

    def test_dangerous_keycodes(self):
        k = fake_air75()
        for code in nk.DANGEROUS_KEYCODES:
            with self.assertRaises(nk.NuphyError):
                k.set_key(0, 0, code)
            with self.assertRaises(nk.NuphyError):
                k.set_toggle(0, 0, nk.kc_name(code))
            with self.assertRaises(nk.NuphyError):
                k.set_tap_dance(0, 0, "KC_A", "KC_B", nk.kc_name(code))
        k.set_key(1, 44, 0x0004)
        k.set_key(1, 44, 0x7E13)             # allowed: it is the factory value of exactly this position
        self.assertEqual(k.layer(1)[44], 0x7E13)
        with self.assertRaises(nk.NuphyError):
            k.set_key(1, 45, 0x7E13)
        with self.assertRaises(ValueError):
            k.set_key(0, 0, 70000)
        with self.assertRaises(ValueError):
            k.set_key(8, 0, 4)

    def test_macros_roundtrip_and_layout(self):
        k = fake_air75()
        mac = {0: ["down:left_gui", "delay:17", "down:space", "up:left_gui", "up:space"], 31: ["down:a", "delay:500", "up:a"]}
        k.set_macros(1, mac)
        self.assertEqual(k.macros(1), mac)
        self.assertEqual(k.macros(0), {})
        area = k.dev.mem[0xC2][2048:]
        ptrs = struct.unpack("<32H", area[:64])
        self.assertEqual(ptrs[0], 64)
        self.assertEqual(area[64:68], bytes([17, 0, 0x40, 0xE3]))
        self.assertTrue(all(64 <= p < 2048 for p in ptrs))
        k.set_macros(1, {})
        self.assertEqual(k.macros(1), {})
        with self.assertRaises(ValueError):
            k.set_macros(0, {0: ["down:a"] * 600})
        with self.assertRaises(ValueError):
            k.set_macros(0, {32: ["down:a"]})

    def test_macro_junk_is_ignored(self):
        k = fake_air75()
        k.dev.mem[0xC2][:64] = struct.pack("<32H", *([0x50] * 32))
        k.dev.mem[0xC2][0x50:0x90] = bytes([1, 0] * 32)
        self.assertEqual(k.macros(0), {})

    def test_light(self):
        k = fake_air75()
        rej = k.set_light(0, {"backlight": {"effect": "static", "brightness": 250, "speed": 4, "color": "102030"},
                              "side": {"effect": "neon", "color": "0a0b0c"}})
        self.assertEqual(rej, [])
        raw = k.light_raw(0)
        self.assertEqual((raw[0], raw[1], raw[2], bytes(raw[6:9])), (3, 100, 0, b"\x10\x20\x30"))
        self.assertEqual((raw[9], bytes(raw[14:17])), (1, b"\x0a\x0b\x0c"))
        self.assertEqual(k.light_raw(1), bytes(22))
        n = len(k.dev.sent)
        k.set_light(0, {"backlight": {"effect": "static"}})
        self.assertFalse(any(f[1] == 0xD6 for f in k.dev.sent[n:]), "no write when nothing changes")
        self.assertNotIn("shape", k.light(0))

    def test_shape_needs_newer_firmware_and_never_writes_past_block(self):
        k = fake_air75()
        with self.assertRaises(nk.NuphyError):
            k.set_light(0, {"shape": {"shape": "moon"}})
        with self.assertRaises(nk.NuphyError):
            k.set_light(0, {"backlight": {"effect": "shape"}})
        dev = FakeKeyboard()
        dev.fw = bytes([17, 0, 1, 0xAA, 6, 0, 0, 0])
        k2 = fake_air75(dev)
        self.assertEqual(k2.light_len, 22)
        self.assertEqual(k2.set_light(0, {"shape": {"shape": "moon", "color": "ff0000"}}), [])
        self.assertEqual(k2.light(0)["shape"]["shape"], "moon")

    def test_rejected_light_field_is_reported(self):
        k = fake_air75()
        k.dev.reject_side_speed = True
        t = time.time()
        self.assertEqual(k.set_light(0, {"side": {"speed": 1, "brightness": 40}}), ["side.speed"])
        self.assertLess(time.time() - t, 3)
        self.assertEqual(k.light(0)["side"]["brightness"], 40)

    def test_led_colours_validated(self):
        k = fake_air75()
        k.set_led_colors({0: "ff0000", 83: "00ff00"}, 1)
        for bad in ({84: "ff0000"}, {104: "ff0000"},{-1: "ff0000"}, {0: "ff00"}, {0: "ff000000"}):
            with self.assertRaises(ValueError):
                k.set_led_colors(bad, 0)
        with self.assertRaises(ValueError):
            k.set_led_colors({0: "ff0000"}, 2)

    def test_advanced_and_settings(self):
        k = fake_air75()
        k.set_tap_dance(1, 3, "KC_A", "KC_B", "KC_LEFT_SHIFT", 180)
        self.assertEqual(k.tap_dances(1), {3: {"tap": "KC_A", "double": "KC_B", "hold": "KC_LEFT_SHIFT", "delay_ms": 180}})
        self.assertEqual(k.tap_dances(0), {})
        k.set_tap_dance(1, 3, None)
        self.assertEqual(k.tap_dances(1), {})
        k.set_toggle(0, 31, "KC_W")
        self.assertEqual(k.toggles(0), {31: "KC_W"})
        k.set_socd(0, 2, "KC_A", 3, 1)
        self.assertEqual(k.socds(0), {2: {"key": "KC_A", "partner": 3, "flag": 1}})
        for fn in (k.set_toggle, k.set_tap_dance, k.set_socd):
            with self.assertRaises(ValueError):
                fn(0, 32, None)
        k.set_sleep(light_off_minutes=9)
        self.assertEqual(k.sleep(), {"enabled": True, "light_off_minutes": 9, "deep_sleep_minutes": 6})
        with self.assertRaises(ValueError):
            k.set_sleep(deep_sleep_minutes=500)
        k.set_func(1, debounce="high", disable_win_key=True)
        self.assertEqual((k.func(1)["debounce"], k.func(1)["disable_win_key"], k.func(0)["debounce"]), ("high", True, "medium"))
        k.set_mode_name(1, "Gaming")
        self.assertEqual((k.mode_name(1), k.mode_name(0)), ("Gaming", ""))
        k.dev.mem[0xFB][:56] = b"\xff" * 56
        self.assertEqual(k.mode_name(0), "")


class KeyboardState(unittest.TestCase):
    def setUp(self):
        self.k = fake_air75()

    def test_read_validates_and_normalises_to_itself(self):
        st = state.strip_info(state.read_device(self.k))
        schema.validate(st)                               # includes the factory DEV_RESET key
        self.assertEqual(schema.normalize(st), st)
        self.assertEqual(state.apply_device(self.k, st, exact=True), [])

    def test_apply_and_converge(self):
        k = self.k
        ch = state.apply_device(k, schema.normalize({"win": {
            "layers": {"2": {"capslock": "esc"}}, "macros": {"4": ["tap:a"]}, "toggle": {"1": "KC_F13"}},
            "sleep": {"enabled": False}}))
        self.assertEqual(len(ch), 4)
        st2 = state.read_device(k)
        self.assertEqual(st2["win"]["layers"]["2"]["capslock"], "KC_ESCAPE")
        self.assertEqual(st2["mac"]["layers"]["2"]["capslock"], "KC_NO")
        self.assertEqual(st2["win"]["macros"], {"4": ["down:a", "delay:10", "up:a", "delay:10"]})
        self.assertEqual(state.apply_device(k, state.strip_info(st2), exact=True), [])

    def test_table_patch_merges_and_null_deletes(self):
        k = self.k
        for i, key in ((0, "KC_A"), (5, "KC_B")):
            k.set_toggle(0, i, key)
        k.set_macros(0, {0: ["down:a", "up:a"], 1: ["down:b", "up:b"]})
        k.set_tap_dance(0, 0, "KC_A", "KC_B", "KC_C", 200)
        k.set_tap_dance(0, 1, "KC_X", "KC_Y", "KC_Z", 150)
        state.apply_device(k, {"mac": {"toggle": {"1": "KC_F13"}, "macros": {"4": ["down:c", "up:c"]},
                                         "tap_dance": {"0": {"hold": "KC_D"}}}})
        self.assertEqual(k.toggles(0), {0: "KC_A", 1: "KC_F13", 5: "KC_B"})
        self.assertEqual(sorted(k.macros(0)), [0, 1, 4])
        self.assertEqual(k.tap_dances(0)[0], {"tap": "KC_A", "double": "KC_B", "hold": "KC_D", "delay_ms": 200})
        self.assertEqual(k.tap_dances(0)[1]["tap"], "KC_X")
        ch = state.apply_device(k, {"mac": {"toggle": {"0": None}, "macros": {"1": None}, "tap_dance": {"1": None}}})
        self.assertEqual(len(ch), 3)
        self.assertEqual(k.toggles(0), {1: "KC_F13", 5: "KC_B"})
        self.assertEqual(sorted(k.macros(0)), [0, 4])
        self.assertEqual(sorted(k.tap_dances(0)), [0])
        self.assertEqual(state.apply_device(k, {"mac": {"toggle": {"0": None}}}), [])

    def test_exact_replaces_tables(self):
        k = self.k
        k.set_toggle(0, 3, "KC_A")
        k.set_macros(0, {0: ["down:a", "up:a"], 1: ["down:b", "up:b"]})
        ch = state.apply_device(k, {"mac": {"toggle": {}, "macros": {"1": ["down:b", "up:b"]}}}, exact=True)
        self.assertEqual(len(ch), 2)
        self.assertEqual((k.toggles(0), sorted(k.macros(0))), ({}, [1]))

    def test_refused_key_does_not_abort_the_rest(self):
        k = self.k
        ch = state.apply_device(k, {"mac": {"layers": {"0": {"a": "DEV_RESET", "b": "KC_C"}}, "settings": {"debounce": "high"}}})
        self.assertTrue(any("REFUSED" in c for c in ch))
        self.assertFalse(any(c.startswith("mac.layers.0.a:") and "REFUSED" not in c for c in ch))
        st = state.read_device(k)
        self.assertEqual((st["mac"]["layers"]["0"]["a"], st["mac"]["layers"]["0"]["b"], st["mac"]["settings"]["debounce"]), ("KC_NO", "KC_C", "high"))

    def test_per_key(self):
        k = self.k
        ch = state.apply_device(k, {"mac": {"lighting": {"per_key": {"esc": "ff0000", "80": "00ff00"}}}})
        self.assertTrue(any("2 key colour" in c for c in ch))
        f = [x for x in k.dev.sent if x[1] == 0xD8][-1]
        self.assertEqual((f[4], bytes(f[8:16])), (8, bytes([0, 255, 0, 0, 80, 0, 255, 0])))


class StateLogic(unittest.TestCase):
    def test_diff(self):
        cur = {"info": {"a": 1}, "x": {"y": 1, "z": [1, 2]}, "color": "00ff8a", "name": "cafe00", "f": 5.1, "b": True}
        self.assertEqual(state.diff(cur, {"x": {"y": 1}}), {})
        self.assertEqual(state.diff(cur, {"x": {"y": 2}}), {"x.y": (1, 2)})
        self.assertEqual(state.diff(cur, {"x": {"z": [1, 3]}}), {"x.z": ([1, 2], [1, 3])})
        self.assertEqual(state.diff(cur, {"color": "00ff88"}), {})
        self.assertIn("color", state.diff(cur, {"color": "00ff00"}))
        self.assertIn("name", state.diff(cur, {"name": "cafe01"}), "tolerance is for colours only")
        self.assertEqual(state.diff(cur, {"info": {"a": 2}}), {})
        self.assertIn("x.q", state.diff(cur, {"x": {"q": True}}))
        self.assertIn("b", state.diff(cur, {"b": 1}))
        self.assertIn("x.y", state.diff(cur, {"x": {"y": True}}))

    def test_diff_null_and_exact(self):
        cur = {"mac": {"toggle": {"0": "KC_A", "5": "KC_B"}, "tap_dance": {"1": {"tap": "KC_A", "delay_ms": 200}}}}
        self.assertEqual(state.diff(cur, {"mac": {"toggle": {"0": None}}}), {"mac.toggle.0": ("KC_A", None)})
        self.assertEqual(state.diff(cur, {"mac": {"toggle": {"9": None}}}), {})
        self.assertEqual(list(state.diff(cur, {"mac": {"tap_dance": {"1": None}}})), ["mac.tap_dance.1"])
        self.assertEqual(state.diff(cur, {"mac": {"toggle": {"0": "KC_A"}}}), {})
        self.assertEqual(state.diff(cur, {"mac": {"toggle": {"0": "KC_A"}}}, exact=True), {"mac.toggle.5": ("KC_B", None)})
        self.assertEqual(state.diff(cur, {"mac": {"toggle": {"0": "KC_A", "5": "KC_B"}}}, exact=True), {})

    def test_unflatten(self):
        self.assertEqual(unflatten({"mac.name": "A", "sleep.enabled": True}), {"mac": {"name": "A"}, "sleep": {"enabled": True}})
        with self.assertRaises(ValueError):
            unflatten({"sleep": 5, "sleep.enabled": True})

    def test_backups(self):
        a, b = paths.backup({"x": 1}, "t"), paths.backup({"x": 2}, "t")
        self.assertNotEqual(a, b)
        with open(b) as f:
            self.assertEqual(json.load(f), {"x": 2})

    def test_lock_excludes(self):
        with paths.device_lock():
            code = ("import os,sys;sys.path.insert(0,%r);from air75ctl import paths\n"
                    "try:\n  paths.device_lock(0.3).__enter__(); print('GOT')\nexcept TimeoutError: print('BLOCKED')" % ROOT)
            out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, env=os.environ).stdout
        self.assertEqual(out.strip(), "BLOCKED")


class Schema(unittest.TestCase):
    def test_accepts(self):
        schema.validate({"sleep": {"enabled": True, "light_off_minutes": 0},
                                      "mac": {"layers": {"0": {"capslock": "KC_ESCAPE", "knob_cw": "KC_F20"}, "3": {"a": "MO(1)"},
                                                         "1": {"left_bracket": "DEV_RESET"}},
                                              "lighting": {"backlight": {"effect": "per_key", "color": "00ff88", "rainbow": False},
                                                           "per_key": {"esc": "ff0000", "83": "00ff00"}},
                                              "macros": {"0": ["down:a", "delay:5", "up:a"], "1": None},
                                              "tap_dance": {"0": {"tap": "KC_A", "double": "KC_B", "hold": "KC_C", "delay_ms": 20}, "1": None},
                                              "toggle": {"1": "KC_W", "2": None}, "socd": {"0": None},
                                              "settings": {"debounce": "low"}, "name": "Work"}})

    def test_rejects(self):
        bad = [{"mac": {"layers": {"0": {"a": "QK_NOPE"}}}}, {"mac": {"layers": {"0": {"a": 4}}}},
               {"mac": {"layers": {"0": {"a": "0x12345"}}}}, {"mac": {"layers": {"0": {"a": "MO(-1)"}}}},
               {"mac": {"layers": {"0": {"a": "TD(64)"}}}}, {"mac": {"layers": {"0": {"a": None}}}},
               {"mac": {"layers": {"4": {"a": "KC_A"}}}}, {"mac": {"layers": {"0": {"zz": "KC_A"}}}},
               {"linux": {"name": "x"}}, {"mac": {"toggle": {"0": "DEV_RESET"}}},
               {"mac": {"tap_dance": {"0": {"hold": "QK_BOOTLOADER"}}}}, {"mac": {"macros": {"32": ["down:a"]}}},
               {"mac": {"macros": {"0": ["explode:a"]}}}, {"mac": {"macros": {"0": ["delay:5"]}}},
               {"sleep": {"light_off_minutes": 128}}, {"mac": {"lighting": {"backlight": {"brightness": 101}}}},
               {"mac": {"lighting": {"per_key": {"200": "ff0000"}}}}, {"mac": {"lighting": {"per_key": {"knob_cw": "ff0000"}}}},
               {"mac": {"lighting": {"per_key": {"esc": "ff00"}}}}, {"mac": {"name": 5}},
               {"mac": {"settings": {}}}, {"sleep": 5}, []]
        for b in bad:
            with self.assertRaises(schema.ValidationError, msg=json.dumps(b)):
                schema.validate(b)

    def test_describe_is_json(self):
        d = schema.describe()
        json.dumps(d)
        self.assertGreater(len(d["paths"]), 15)
        self.assertTrue(any("KEY" in p["path"] for p in d["paths"]))


class Mcp(unittest.TestCase):
    def test_protocol(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "air75_describe", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "air75_set", "arguments": {"changes": {"sleep.light_off_minutes": 500}}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "air75_keycodes", "arguments": {"pattern": "ble"}}},
                {"jsonrpc": "2.0", "id": 6, "method": "nope"}, [1, 2], {"jsonrpc": "2.0", "id": 7, "method": "ping"},
                {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "nope"}}]
        out = subprocess.run([sys.executable, "-B", "-m", "air75ctl", "mcp"], input="\n".join(map(json.dumps, msgs)) + "\nnot json\n",
                             capture_output=True, text=True, cwd=ROOT, env=os.environ).stdout
        rs = {r["id"]: r for r in map(json.loads, out.strip().splitlines())}
        self.assertEqual(sorted(rs), [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(rs[1]["result"]["serverInfo"]["name"], "air75ctl")
        self.assertGreaterEqual(len(rs[2]["result"]["tools"]), 8)
        self.assertIn("macro_grammar", rs[3]["result"]["content"][0]["text"])
        self.assertTrue(rs[4]["result"]["isError"])
        self.assertIn("0..127", rs[4]["result"]["content"][0]["text"])
        self.assertIn("LNK_BLE1", rs[5]["result"]["content"][0]["text"])
        self.assertEqual(rs[6]["error"]["code"], -32601)
        self.assertEqual(rs[7]["result"], {})
        self.assertTrue(rs[8]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
