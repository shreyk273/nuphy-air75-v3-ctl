"""air75ctl: configure a NuPhy Air75 V3 keyboard over its USB cable.

  air75ctl status                     summary                              (--json)
  air75ctl get [PATH]                 live state, e.g. get mac.lighting    (JSON)
  air75ctl set PATH=VALUE ...         validated change, backed up first
  air75ctl describe                   every setting path, type and range   (JSON)
  air75ctl keycodes PATTERN           search keycode names
  air75ctl dump [-o FILE]             the whole configuration as one JSON document
  air75ctl diff FILE                  what apply would change
  air75ctl apply FILE                 write only the differences
  air75ctl keys [SECONDS]             show which keys you press
  air75ctl undo [BACKUP] | backups    revert the last change, or list backups
  air75ctl doctor                     check the library and the connection
  air75ctl ui [--port N]              control panel in the browser
  air75ctl mcp                        MCP server (stdio) for AI tools
"""
from __future__ import annotations

import argparse
import json
import sys

from . import paths  # device modules are imported by the commands that need them


def status_lines(s: dict) -> list[str]:
    if "error" in s:
        return [f"keyboard:  {s['error']}"]
    bl = s[s["info"]["active_mode"]]["lighting"]["backlight"]
    sl = s["sleep"]
    return [f"keyboard:  {s['info']['model']} fw {s['info']['firmware']} | {s['info']['active_mode']} mode | "
            f"backlight {bl['effect']} {bl['brightness']}% | sleep "
            f"{'%d/%d min' % (sl['light_off_minutes'], sl['deep_sleep_minutes']) if sl['enabled'] else 'off'}"]


_TEXT_KINDS = ("color", "str", "keycode")


def _is_text(path: str) -> bool:
    """Does the schema want text at this path (so `808080` is a colour and `2024` a name, not numbers)?"""
    import re
    from . import schema
    for pat, spec, _note in schema.RULES:
        if re.fullmatch(pat, path):
            return spec[0] in _TEXT_KINDS
    return False


def parse_pairs(pairs) -> dict:
    """PATH=VALUE words to a nested dict; values are JSON or bare strings. Where the schema
    wants text, a value that happens to parse as a JSON number stays the text that was typed."""
    from .mcp import unflatten
    flat = {}
    for p in pairs:
        key, eq, raw = p.partition("=")
        if not eq:
            raise ValueError(f"expected PATH=VALUE, got {p!r}")
        try:
            val = json.loads(raw)
        except json.JSONDecodeError:
            val = raw
        if val is not None and not isinstance(val, (str, dict, list)) and _is_text(key):
            val = raw
        flat[key] = val
    return unflatten(flat)


def doctor():
    from . import hid, nuphy
    try:
        found = hid.enumerate(nuphy.VID)
    except OSError as e:
        print("hidapi:     NOT FOUND:", e)
        return 1
    print("hidapi:     ok")
    if any(i.product_id == nuphy.PID_WIRED for i in found):
        try:
            with paths.device_lock(), nuphy.Air75() as k:
                print(f"keyboard:   ok, fw {k.firmware()}, {k.current_mode()} mode")
        except Exception as e:
            print("keyboard:   FAILED:", e)
            return 1
    elif any(i.product_id == nuphy.PID_DONGLE for i in found):
        print("keyboard:   only its 2.4G dongle is connected; configuration needs the USB cable")
        return 1
    else:
        print("keyboard:   not connected (connect it with its USB cable)")
        return 1
    print("backups:   ", len(paths.backups()), "in", paths.BACKUPS)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="air75ctl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    p = sub.add_parser("status"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("get"); p.add_argument("path", nargs="?", default="")
    p = sub.add_parser("set"); p.add_argument("pairs", nargs="+")
    sub.add_parser("describe")
    p = sub.add_parser("keycodes"); p.add_argument("pattern")
    p = sub.add_parser("dump"); p.add_argument("-o", "--out")
    for name in ("diff", "apply"):
        p = sub.add_parser(name); p.add_argument("file")
    p = sub.add_parser("keys"); p.add_argument("seconds", nargs="?", type=float, default=5)
    for name in ("backups", "doctor", "mcp"):
        sub.add_parser(name)
    p = sub.add_parser("undo"); p.add_argument("backup", nargs="?")
    p = sub.add_parser("ui"); p.add_argument("--port", type=int, default=8765); p.add_argument("--no-open", action="store_true")
    a = ap.parse_args(argv)

    try:
        if a.cmd in ("status", "get", "set", "describe", "keycodes", "dump", "diff", "apply", "keys", "undo", "mcp"):
            from . import mcp, schema, state
        if a.cmd == "status":
            s = state.read()
            print(json.dumps(s, indent=1) if a.json else "\n".join(status_lines(s)))
            return 1 if "error" in s else 0
        elif a.cmd == "get":
            print(json.dumps(mcp.call("air75_get", {"path": a.path}), indent=1))
        elif a.cmd == "set":
            changes = state.apply(parse_pairs(a.pairs))
            print("\n".join(changes) if changes else "no changes")
        elif a.cmd == "describe":
            print(json.dumps(schema.describe(), indent=1))
        elif a.cmd == "keycodes":
            print("\n".join(mcp.call("air75_keycodes", {"pattern": a.pattern})))
        elif a.cmd == "dump":
            s = state.read()
            if "error" in s:
                raise RuntimeError(s["error"])
            text = json.dumps(s, indent=2)
            if a.out:
                with open(a.out, "w") as f:
                    f.write(text + "\n")
                print("wrote", a.out)
            else:
                print(text)
        elif a.cmd == "diff":
            with open(a.file) as f:
                desired = state.strip_info(json.load(f))
            schema.validate(desired)
            desired = schema.normalize(desired)
            cur = state.read()
            if "error" in cur:
                raise RuntimeError(cur["error"])
            for key, (old, new) in state.diff(cur, desired, exact=True).items():
                print(f"{key}: {old!r} -> {new!r}")
        elif a.cmd == "apply":
            with open(a.file) as f:
                changes = state.apply(state.strip_info(json.load(f)), exact=True)
            print("\n".join(changes) if changes else "no changes")
        elif a.cmd == "keys":
            print(f"press keys for {a.seconds:g} s ...")
            for e in mcp.call("air75_key_events", {"seconds": a.seconds}):
                print(e)
        elif a.cmd == "backups":
            print("\n".join(paths.backups()))
        elif a.cmd == "undo":
            print(json.dumps(mcp.call("air75_undo", {"backup": a.backup} if a.backup else {}), indent=1))
        elif a.cmd == "doctor":
            return doctor()
        elif a.cmd == "ui":
            from . import server
            server.serve(a.port, not a.no_open)
        elif a.cmd == "mcp":
            mcp.serve()
    except (KeyError, ValueError, TimeoutError, OSError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # device/protocol errors
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
