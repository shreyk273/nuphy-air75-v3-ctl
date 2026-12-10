"""Command line, panel server and MCP glue, without hardware:  python3 -m unittest tests.test_cli"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

# always a private directory, shared by all test modules: an exported AIR75CTL_HOME is the user's real data
os.environ["AIR75CTL_HOME"] = os.environ["_AIR75CTL_TEST_HOME"] = (
    os.environ.get("_AIR75CTL_TEST_HOME") or tempfile.mkdtemp(prefix="air75ctl-test-"))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from air75ctl import cli, mcp, nuphy as nk, paths, schema, server, state  # noqa: E402


def quiet(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = fn(*a, **kw)
    return rc, out.getvalue()


class ParsePairs(unittest.TestCase):
    def test_digit_only_colour_and_name_stay_text(self):
        d = cli.parse_pairs(["mac.lighting.backlight.color=808080", "win.lighting.side.color=1e3456",
                             "mac.name=2024", "mac.lighting.per_key.5=112233"])
        schema.validate(d)
        self.assertEqual(d["mac"]["lighting"]["backlight"]["color"], "808080")
        self.assertEqual(d["win"]["lighting"]["side"]["color"], "1e3456")
        self.assertEqual(d["mac"]["name"], "2024")
        self.assertEqual(d["mac"]["lighting"]["per_key"]["5"], "112233")

    def test_other_kinds_keep_json_types(self):
        d = cli.parse_pairs(["sleep.light_off_minutes=9", "sleep.enabled=true", "mac.toggle.3=null",
                             "mac.name=true", "mac.layers.0.capslock=KC_ESCAPE"])
        schema.validate(d)
        self.assertEqual(d["sleep"], {"light_off_minutes": 9, "enabled": True})
        self.assertIsNone(d["mac"]["toggle"]["3"])
        self.assertEqual(d["mac"]["name"], "true")
        self.assertEqual(d["mac"]["layers"]["0"]["capslock"], "KC_ESCAPE")

    def test_wrong_value_is_still_rejected(self):
        with self.assertRaises(schema.ValidationError):
            schema.validate(cli.parse_pairs(["mac.lighting.backlight.color=8080"]))
        with self.assertRaises(schema.ValidationError):
            schema.validate(cli.parse_pairs(["sleep.light_off_minutes=abc"]))
        with self.assertRaises(ValueError):
            cli.parse_pairs(["nonsense"])


class LazyImports(unittest.TestCase):
    def test_device_free_commands_do_not_load_device_modules(self):
        code = ("import sys, runpy\nsys.argv = ['air75ctl', %r]\n"
                "try:\n runpy.run_module('air75ctl', run_name='__main__')\nexcept SystemExit:\n pass\n"
                "bad = sorted(m for m in sys.modules if m in ('ctypes', 'air75ctl.hid', 'air75ctl.state',"
                " 'air75ctl.schema', 'air75ctl.mcp', 'air75ctl.nuphy'))\n"
                "print('LOADED', bad)")
        for cmd in ("--help", "backups"):
            out = subprocess.run([sys.executable, "-B", "-c", code % cmd], capture_output=True, text=True, cwd=ROOT,
                                 env=os.environ).stdout
            self.assertIn("LOADED []", out, cmd)

    def test_status_lines_for_an_absent_keyboard(self):
        self.assertEqual(cli.status_lines({"error": "not connected"}), ["keyboard:  not connected"])


class MainWiring(unittest.TestCase):
    def test_validation_error_is_reported(self):
        with mock.patch.object(state, "apply", side_effect=schema.ValidationError("sleep.light_off_minutes: must be 0..127")) as ap:
            rc, out = quiet(cli.main, ["set", "sleep.light_off_minutes=500", "mac.layers.0.capslock=KC_ESCAPE"])
        self.assertEqual(rc, 1)
        self.assertIn("error: sleep.light_off_minutes", out)
        self.assertEqual(ap.call_args[0][0]["mac"]["layers"]["0"]["capslock"], "KC_ESCAPE")

    def test_describe_runs(self):
        rc, out = quiet(cli.main, ["describe"])
        self.assertEqual(rc, 0)
        self.assertIn("macro_grammar", json.loads(out))

    def test_absent_keyboard_is_one_error_line(self):
        with mock.patch.object(state, "read", return_value={"error": "NuPhy keyboard 19f5:1028 not connected"}):
            rc, out = quiet(cli.main, ["status"])
            self.assertEqual((rc, out.strip()), (1, "keyboard:  NuPhy keyboard 19f5:1028 not connected"))
            rc, out = quiet(cli.main, ["dump"])
            self.assertEqual((rc, out.strip()), (1, "error: NuPhy keyboard 19f5:1028 not connected"))


class TestHome(unittest.TestCase):
    def test_exported_home_is_never_used(self):
        """Every test module moves AIR75CTL_HOME to a private directory before air75ctl is imported."""
        self.assertEqual(os.path.abspath(paths.HOME), os.path.abspath(os.environ["_AIR75CTL_TEST_HOME"]))
        tests = os.path.join(ROOT, "tests")
        mods = sorted(f[:-3] for f in os.listdir(tests) if f.startswith("test_") and f.endswith(".py"))
        with tempfile.TemporaryDirectory() as mine:
            env = {k: v for k, v in os.environ.items() if k != "_AIR75CTL_TEST_HOME"} | {"AIR75CTL_HOME": mine}
            for mod in mods:                                         # each one alone: any of them may be imported first
                r = subprocess.run([sys.executable, "-B", "-c", f"import {mod}; from air75ctl import paths; print(paths.HOME)"],
                                   cwd=tests, env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                home = r.stdout.strip().splitlines()[-1]
                self.assertNotEqual(os.path.realpath(home), os.path.realpath(mine), mod)
                self.assertIn("air75ctl-test-", home, mod)
            self.assertEqual(os.listdir(mine), [])


class PanelServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.srv.server_port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.reads = 0

        def read():
            self.reads += 1
            return {}
        for p in (mock.patch.object(state, "read", read), mock.patch.object(state, "apply", lambda body: ["x"])):
            p.start()
            self.addCleanup(p.stop)

    def req(self, path, headers=None, data=None):
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(r, timeout=5) as f:
                return f.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_get_from_another_site_reads_nothing(self):
        for site in ("cross-site", "same-site"):
            self.assertEqual(self.req("/api/state", {"Sec-Fetch-Site": site}), 403)
        self.assertEqual(self.req("/api/state", {"Origin": "http://evil.example"}), 403)
        self.assertEqual(self.req("/api/state", {"Host": "evil.example"}), 403)
        self.assertEqual(self.reads, 0)

    def test_own_page_and_plain_clients_still_work(self):
        self.assertEqual(self.req("/api/state", {"Sec-Fetch-Site": "same-origin"}), 200)
        self.assertEqual(self.req("/api/state", {"Sec-Fetch-Site": "none"}), 200)
        self.assertEqual(self.req("/api/state"), 200)
        self.assertEqual(self.reads, 3)
        self.assertEqual(self.req("/", {"Sec-Fetch-Site": "cross-site"}), 200)   # the page itself holds no device data
        self.assertEqual(self.req("/api/meta"), 200)

    def test_post_origin_and_body_size(self):
        js = {"Content-Type": "application/json"}
        self.assertEqual(self.req("/api/apply", {**js, "Origin": f"http://127.0.0.1:{self.port}"}, b"{}"), 200)
        self.assertEqual(self.req("/api/apply", {**js, "Origin": f"http://localhost:{self.port}"}, b"{}"), 200)
        self.assertEqual(self.req("/api/apply", {**js, "Origin": "http://127.0.0.1:1"}, b"{}"), 403)
        self.assertEqual(self.req("/api/apply", {**js, "Sec-Fetch-Site": "cross-site"}, b"{}"), 403)
        self.assertEqual(self.req("/api/apply", {**js, "Content-Length": str(server.MAX_BODY + 1)}, b"{}"), 400)
        self.assertEqual(self.req("/api/apply", {**js, "Content-Length": "-1"}, b"{}"), 400)

    def test_meta_lists_keys_without_dangerous_keycodes(self):
        m = server.meta()
        self.assertEqual(len(m["keys"]), 86)
        self.assertFalse({nk.KC[n] for n in m["keycodes"]} & nk.DANGEROUS_KEYCODES)


class McpKeyEvents(unittest.TestCase):
    def test_seconds_are_bounded(self):
        self.assertEqual(mcp._seconds(float("nan")), 5.0)
        self.assertEqual(mcp._seconds("NaN"), 5.0)
        self.assertEqual(mcp._seconds(-3), 0.0)
        self.assertEqual(mcp._seconds(1e9), 20.0)
        self.assertEqual(mcp._seconds(float("inf")), 20.0)
        self.assertEqual(mcp._seconds(2), 2.0)

    def test_nan_reaches_the_keyboard_as_a_finite_time(self):
        got = []

        class KB:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def watch_keys(self, s):
                got.append(s)
                return []
        with mock.patch.object(nk, "Air75", KB):
            self.assertEqual(mcp.call("air75_key_events", {"seconds": float("nan")}), [])
        self.assertEqual(got, [5.0])


if __name__ == "__main__":
    unittest.main()
