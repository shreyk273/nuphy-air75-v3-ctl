"""apply / backup / undo logic on the simulated keyboard:  python3 -m unittest tests.test_state"""
import json
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

# always a private directory, shared by all test modules: an exported AIR75CTL_HOME is the user's real data
os.environ["AIR75CTL_HOME"] = os.environ["_AIR75CTL_TEST_HOME"] = (
    os.environ.get("_AIR75CTL_TEST_HOME") or tempfile.mkdtemp(prefix="air75ctl-test-"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from air75ctl import mcp, nuphy as nk, paths, schema, state  # noqa: E402
from fakes import fake_air75  # noqa: E402

KB_WRITES = {0xB3, 0xB6, 0xB9, 0xBC, 0xC3, 0xD6, 0xD8, 0xE2, 0xF5, 0xFC}


class Base(unittest.TestCase):
    def setUp(self):
        self.kb = fake_air75()
        self.on = True
        self.opened = 0
        test = self

        def open_():
            test.opened += 1
            if not test.on:
                raise nk.NuphyError("NuPhy keyboard 19f5:1028 not connected")
            return test.kb
        p = mock.patch.object(state, "OPEN", open_)
        p.start()
        self.addCleanup(p.stop)
        for f in paths.backups():
            os.remove(os.path.join(paths.BACKUPS, f))

    def live(self):
        return state.strip_info(state.read())

    def minutes(self):
        return self.kb.sleep()["light_off_minutes"]

    def set_minutes(self, n, **kw):
        return state.apply({"sleep": {"light_off_minutes": n}}, **kw)

    def kb_writes(self, since=0):
        return [f for f in self.kb.dev.sent[since:] if f[1] in KB_WRITES]

    def fail_once(self, method="set_func"):
        """The next call of `method` fails once; the roll back that follows works."""
        real, n = getattr(self.kb, method), []

        def flaky(*a, **kw):
            n.append(1)
            if len(n) == 1:
                raise nk.NuphyError("no reply")
            return real(*a, **kw)
        return mock.patch.object(self.kb, method, flaky)


class Undo(Base):
    def test_one_undo_reverts_the_change(self):
        snap = self.live()
        state.apply({"sleep": {"light_off_minutes": 9}, "mac": {"layers": {"0": {"a": "KC_B"}}}})
        self.assertEqual(len(paths.backups()), 1, "one backup for the whole change")
        with open(os.path.join(paths.BACKUPS, paths.backups()[0])) as f:
            self.assertEqual(sorted(json.load(f)), ["mac", "sleep", "win"])
        out = mcp.call("air75_undo", {})
        self.assertIn("pre-apply", out["restored_from"])
        self.assertEqual(self.live(), snap)

    def test_a_set_that_changes_nothing_writes_no_backup_and_does_not_shadow_undo(self):
        self.set_minutes(9)
        self.assertEqual(self.set_minutes(9), [])
        self.assertEqual(len(paths.backups()), 1)
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 5)

    def test_repeated_undo_walks_back_and_a_new_change_is_undone_first(self):
        for n in (9, 11):                                       # 5 -> 9 -> 11, well inside one second
            self.set_minutes(n)
        self.assertEqual(paths.backups(), sorted(paths.backups()))
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 9, "the newest change goes first")
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 5, "a second undo steps further back, not forward")
        with self.assertRaises(ValueError):
            mcp.call("air75_undo", {})                          # nothing older is left
        self.set_minutes(11)
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 5)

    def test_backup_names_sort_in_creation_order(self):
        made = [os.path.basename(paths.backup({"n": i}, "pre-apply")) for i in range(30)]
        self.assertEqual(made, sorted(made))
        self.assertEqual(paths.backups(), made)

    def test_undo_pick(self):
        pick = state.undo_pick
        self.assertIsNone(pick([]))
        self.assertEqual(pick(["1-pre-apply.json", "2-pre-restore.json"]), "2-pre-restore.json")
        self.assertEqual(pick(["1-pre-apply.json", "2-pre-restore.json", "3-pre-undo.json"]), "1-pre-apply.json")
        self.assertEqual(pick(["1-pre-apply.json", "2-pre-apply.json", "3-pre-undo.json"]), "1-pre-apply.json")
        self.assertEqual(pick(["1-pre-apply.json", "2-pre-undo.json", "3-pre-apply.json"]), "3-pre-apply.json")
        self.assertIsNone(pick(["1-pre-apply.json", "2-pre-undo.json"]))

    def test_unknown_backup_name_is_an_error(self):
        with self.assertRaises(ValueError):
            mcp.call("air75_undo", {"backup": "nope.json"})

    def test_rolled_back_apply_leaves_no_backup_to_shadow_undo(self):
        for n in (9, 11):
            self.set_minutes(n)
        files = paths.backups()
        with self.fail_once(), self.assertRaises(nk.NuphyError):
            state.apply({"sleep": {"light_off_minutes": 5}, "mac": {"settings": {"debounce": "high"}}})
        self.assertEqual(self.minutes(), 11, "put back")
        self.assertEqual(paths.backups(), files, "the backup of a change that did not happen is gone")
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 9)
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 5)

    def test_rolled_back_undo_leaves_no_pre_undo_marker(self):
        self.set_minutes(9)
        state.apply({"sleep": {"light_off_minutes": 11}, "mac": {"settings": {"debounce": "high"}}})
        with self.fail_once(), self.assertRaises(nk.NuphyError):
            mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 11)
        self.assertFalse([f for f in paths.backups() if "pre-undo" in f])
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 9, "one step back, not two")
        mcp.call("air75_undo", {})
        self.assertEqual(self.minutes(), 5)

    def test_named_restore_is_a_change_that_plain_undo_reverts_and_then_walks_on(self):
        for n in (9, 11):
            self.set_minutes(n)
        first, newest = paths.backups()
        mcp.call("air75_undo", {"backup": first})
        self.assertEqual(self.minutes(), 5)
        seen = []
        for _ in range(3):
            self.assertNotEqual(mcp.call("air75_undo", {})["changed"], "nothing to change")
            seen.append(self.minutes())
        self.assertEqual(seen, [11, 9, 5], "the jump, then each set, newest first")
        with self.assertRaises(ValueError):
            mcp.call("air75_undo", {})

    def test_undo_passes_over_a_backup_that_changes_nothing(self):
        for n in (9, 11):
            self.set_minutes(n)
        first, newest = paths.backups()
        self.set_minutes(9, reason="by-other-means")             # already where `newest` would put it
        out = mcp.call("air75_undo", {})
        self.assertEqual((out["restored_from"], self.minutes()), (first, 5), "not stuck on the newest file")
        out = mcp.call("air75_undo", {})                        # nothing older: says so, changes nothing
        self.assertEqual((out["changed"], self.minutes()), ("nothing to change", 5))

    def test_undo_restores_exactly_including_the_factory_reset_key(self):
        snap = self.live()
        state.apply({"mac": {"layers": {"1": {"left_bracket": "KC_A"}, "0": {"a": "KC_B"}},
                             "toggle": {"3": "KC_W"}, "macros": {"0": ["down:a", "up:a"]}}})
        self.assertNotEqual(self.live(), snap)
        mcp.call("air75_undo", {})
        self.assertEqual(self.live(), snap)

    def test_apply_says_which_lines_are_real(self):
        ch = state.apply({"sleep": {"light_off_minutes": 9}, "mac": {"layers": {"0": {"a": "DEV_RESET"}}}})
        self.assertEqual(ch.real, ["sleep.light_off_minutes: 5 -> 9"])
        self.assertEqual(len(ch), 2)
        self.assertEqual(self.set_minutes(9).real, [])


class Failures(Base):
    def test_absent_keyboard_raises_before_any_write(self):
        self.on = False
        with self.assertRaises(nk.NuphyError):
            self.set_minutes(9)
        self.assertEqual(self.kb_writes(), [])
        self.assertEqual(paths.backups(), [])

    def test_patch_that_cannot_be_stored_writes_nothing(self):
        with self.assertRaises(schema.ValidationError):
            state.apply({"mac": {"macros": {"0": ["tap:a"] * 200, "1": ["tap:b"] * 200}}})
        self.assertEqual(self.kb_writes(), [])
        self.assertEqual(paths.backups(), [])

    def test_failure_midway_is_rolled_back(self):
        before = self.live()
        with mock.patch.object(self.kb, "set_func", side_effect=nk.NuphyError("no reply")):
            with self.assertRaises(nk.NuphyError):
                state.apply({"sleep": {"light_off_minutes": 9}, "mac": {
                    "layers": {"0": {"a": "KC_B"}}, "settings": {"debounce": "high"}}})
        self.assertEqual(self.live(), before)
        self.assertEqual(paths.backups(), [], "it would equal the live state and only shadow undo")

    def test_failed_roll_back_is_retried_once_on_a_new_handle(self):
        before = self.live()
        self.opened = 0
        real, calls = state.apply_device, []

        def flaky(k, desired, exact=False, cur=None):
            calls.append(1)
            if len(calls) == 1:
                raise nk.NuphyError("no reply")
            if len(calls) == 2:
                raise OSError("write failed")                   # the old handle is dead
            return real(k, desired, exact=exact, cur=cur)
        with mock.patch.object(state, "apply_device", flaky), self.assertRaises(nk.NuphyError):
            self.set_minutes(9)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.opened, 2, "one more handle for the retry")
        self.assertEqual(self.live(), before)

    def test_failed_roll_back_says_so_and_names_the_backup(self):
        real = state.apply_device

        def dead_after_first(k, desired, exact=False, cur=None):
            if exact:
                raise OSError("write failed")
            real(k, desired, exact=exact, cur=cur)
            raise nk.NuphyError("no reply")
        with mock.patch.object(state, "apply_device", dead_after_first), self.assertRaises(RuntimeError) as e:
            self.set_minutes(9)
        msg = str(e.exception)
        self.assertIn("partly configured", msg)
        self.assertIn(paths.backups()[-1], msg)
        self.assertEqual(self.opened, 2, "one retry on a new handle, no loop")


class Refused(Base):
    def test_refusal_notes_are_not_counted_as_changes(self):
        k = self.kb
        ch = state.apply_device(k, {"mac": {"layers": {"0": {"a": "DEV_RESET"}}}})
        self.assertEqual((len(ch), ch.real, ch.refused), (1, [], {"mac.layers.0.a"}))
        ch = state.apply_device(k, {"mac": {"layers": {"0": {"a": "KC_B"}}}})
        self.assertEqual((ch.real, ch.refused), (list(ch), set()))

    def test_everything_refused_leaves_no_backup(self):
        ch = state.apply({"mac": {"layers": {"0": {"a": "DEV_RESET"}}}})
        self.assertTrue(any("REFUSED" in c for c in ch))
        self.assertEqual(paths.backups(), [])

    def test_lighting_field_the_firmware_did_not_take_is_reported(self):
        self.kb.dev.reject_side_speed = True
        have = self.kb.light(0)["side"]["speed"]
        ch = state.apply({"mac": {"lighting": {"side": {"speed": 4 - have if have != 2 else 1, "brightness": 40}}}})
        self.assertTrue(any("NOT ACCEPTED" in c for c in ch), ch)
        side = self.kb.light(0)["side"]
        self.assertEqual((side["speed"], side["brightness"]), (have, 40))


class Reads(Base):
    def test_get(self):
        self.assertEqual(mcp.call("air75_get", {"path": "sleep.light_off_minutes"}), 5)
        self.assertEqual(sorted(mcp.call("air75_get", {})), ["info", "mac", "sleep", "win"])
        with self.assertRaises(KeyError):
            mcp.call("air75_get", {"path": "mac.nope"})

    def test_absent_keyboard_reads_as_an_error(self):
        self.on = False
        self.assertIn("error", state.read())
        with self.assertRaises(RuntimeError):
            mcp.call("air75_get", {"path": "sleep"})

    def test_a_change_reads_the_keyboard_once(self):
        k, n = self.kb, []
        xfer = k.dev.write

        def w(*a, **kw):
            n.append(a[0][1])
            return xfer(*a, **kw)
        k.dev.write = w
        state.read()
        one = len(n)
        n.clear()
        state.apply({"mac": {"layers": {"0": {"a": "KC_B"}}}})
        self.assertEqual(len([c for c in n if c not in KB_WRITES]), one)


class Validation(Base):
    def rejected(self, patch):
        kb = len(self.kb.dev.sent)
        with self.assertRaises(schema.ValidationError, msg=patch):
            state.apply(patch)
        self.assertEqual(self.kb_writes(kb), [], patch)
        self.assertEqual(paths.backups(), [], patch)

    def test_values_the_keyboard_cannot_hold_are_errors_before_any_write(self):
        also = {"sleep": {"light_off_minutes": 9}}
        for patch in (
                {**also, "mac": {"macros": {"0": ["down:a", "delay:-5", "up:a"]}}},
                {**also, "mac": {"macros": {"0": ["down:a", "delay:1.5", "up:a"]}}},
                {**also, "mac": {"macros": {"0": ["tap:a"] * 200, "1": ["tap:b"] * 200}}},
                {**also, "mac": {"toggle": {"0": "KC_NO"}}},
                {**also, "mac": {"toggle": {"0": "0xFFFF"}}},
                {**also, "mac": {"socd": {"0": {"key": "KC_NO", "partner": 3}}}},
                {**also, "mac": {"socd": {"0": {"partner": 3}}}},
                {**also, "mac": {"tap_dance": {"0": {"delay_ms": 300}}}},
                {**also, "mac": {"tap_dance": {"0": {"tap": "KC_NO", "double": "KC_NO", "hold": "KC_NO"}}}},
                {**also, "bogus": {"x": 1}},
        ):
            self.rejected(patch)

    def test_macro_table_is_measured_together_with_what_is_stored(self):
        state.apply({"mac": {"macros": {"0": ["tap:a"] * 200}}})
        for f in paths.backups():
            os.remove(os.path.join(paths.BACKUPS, f))
        self.rejected({"sleep": {"light_off_minutes": 9}, "mac": {"macros": {"1": ["tap:b"] * 200}}})
        state.apply({"mac": {"macros": {"0": None, "1": ["tap:b"] * 200}}})  # replacing fits
        self.assertEqual(sorted(self.kb.macros(0)), [1])

    def test_partial_records_extend_an_existing_slot(self):
        state.apply({"mac": {"socd": {"0": {"key": "KC_A", "partner": 1}}, "tap_dance": {"0": {"tap": "KC_A"}}}})
        state.apply({"mac": {"socd": {"0": {"partner": 3}}, "tap_dance": {"0": {"delay_ms": 300}}}})
        mac = self.live()["mac"]
        self.assertEqual(mac["socd"]["0"], {"key": "KC_A", "partner": 3, "flag": 0})
        self.assertEqual(mac["tap_dance"]["0"]["delay_ms"], 300)

    def test_every_valid_keycode_spelling_reads_back_writable(self):
        for name in ("KC_A", "MO(1)", "MACRO(31)", "TD(0)", "TGL(31)", "SOCD(5)", "KC_TRANSPARENT", "0x00FF"):
            schema.validate({"mac": {"tap_dance": {"0": {"tap": name}}}})

    def test_unwritable_keycode_is_a_validation_error_not_a_crash(self):
        for code in range(0x10000):
            name = nk.kc_name(code)
            try:
                schema.validate({"mac": {"tap_dance": {"0": {"tap": name}}}})
            except schema.ValidationError:
                continue
            self.assertEqual(nk.kc_code(schema.normalize({"mac": {"layers": {"0": {"a": name}}}})
                                        ["mac"]["layers"]["0"]["a"]), code)


class Convergence(Base):
    """Applying any validated patch a second time writes nothing and reports nothing."""

    FIXED = [
        {"mac": {"toggle": {"0": "KC_A"}, "socd": {"1": {"key": "KC_A"}}, "tap_dance": {"2": {"hold": "KC_B"}}}},
        {"mac": {"toggle": {"0": None}, "socd": {"1": None}, "tap_dance": {"2": None}, "macros": {"3": None}}},
        {"win": {"macros": {"0": ["tap:a", "delay:20"], "31": ["down:b", "up:b"]}, "name": "games"}},
        {"mac": {"layers": {"0": {"a": "DEV_RESET", "capslock": "esc"}, "1": {"left_bracket": "DEV_RESET"}}}},
        {"mac": {"lighting": {"backlight": {"effect": "wave", "color": "00FF88", "speed": 1},
                              "side": {"effect": "neon", "brightness": 40}}}},
    ]

    def random_patch(self, rnd):
        pick, kc = rnd.choice, lambda: rnd.choice(["KC_A", "KC_B", "esc", "MO(1)", "TD(3)", "KC_F13", "KC_NO"])
        col = lambda: "%06X" % rnd.randrange(1 << 24)
        slot = lambda: str(rnd.randrange(4))
        mode = {
            "name": lambda: pick(["", "work", "games"]),
            "layers": lambda: {str(rnd.randrange(4)): {pick(["a", "s", "capslock", "f12"]): kc()}},
            "lighting": lambda: {pick(["backlight", "side"]): dict(rnd.sample([
                ("brightness", rnd.randrange(101)), ("speed", rnd.randrange(5)), ("color", col()),
                ("rainbow", pick([True, False]))], 2))},
            "settings": lambda: {"debounce": pick(list(nk.DEBOUNCE_R)), "disable_win_key": pick([True, False])},
            "macros": lambda: {slot(): pick([None, ["tap:a"], ["down:b", "delay:%d" % rnd.randrange(1, 500), "up:b"]])},
            "tap_dance": lambda: {slot(): pick([None, {"tap": kc(), "delay_ms": rnd.randrange(5001)}, {"hold": kc(), "double": kc()}])},
            "toggle": lambda: {slot(): pick([None, kc()])},
            "socd": lambda: {slot(): pick([None, {"key": kc(), "partner": rnd.randrange(256)}, {"flag": rnd.randrange(256)}])},
        }
        body = {m: {g: mode[g]() for g in rnd.sample(sorted(mode), rnd.randrange(1, 4))} for m in rnd.sample(nk.MODES, 1)}
        if rnd.random() < 0.3:
            body["sleep"] = {"light_off_minutes": rnd.randrange(128), "enabled": pick([True, False])}
        return body

    def settle(self, patch, exact=False):
        try:
            first = state.apply(patch, exact=exact)
        except schema.ValidationError:
            return None                                          # not a validated patch: nothing may have been written
        kb, files = len(self.kb.dev.sent), paths.backups()
        again = state.apply(patch, exact=exact)
        self.assertEqual(self.kb_writes(kb), [], f"{patch}\nfirst: {first}\nagain: {again}")
        self.assertEqual([c for c in again if "->" in c], [], patch)
        self.assertEqual(paths.backups()[-1:], files[-1:], "nothing changes, so no backup")
        return first

    def test_fixed_cases(self):
        for patch in self.FIXED:
            self.assertIsNotNone(self.settle(patch), patch)

    def test_random_patches(self):
        rnd, applied = random.Random(20261120), 0
        for _ in range(300):
            patch = self.random_patch(rnd)
            before = len(self.kb_writes())
            if self.settle(patch) is None:
                self.assertEqual(len(self.kb_writes()), before, f"rejected but written: {patch}")
            else:
                applied += 1
        self.assertGreater(applied, 150)

    def test_restoring_a_snapshot_twice(self):
        rnd = random.Random(7)
        snap = self.live()
        for _ in range(20):
            try:
                state.apply(self.random_patch(rnd))
            except schema.ValidationError:
                pass
        self.settle(snap, exact=True)
        self.assertEqual(self.live(), snap)


if __name__ == "__main__":
    unittest.main()
