"""MCP server (stdio, JSON-RPC 2.0), so AI tools can inspect and change the keyboard.

Register it with your MCP client as the command `air75ctl mcp`.
"""
from __future__ import annotations

import json
import sys

from . import nuphy as nk
from . import paths, schema, state

TOOLS = [
    {"name": "air75_status", "description": "Firmware, active mode and headline settings of the NuPhy Air75 V3 keyboard.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "air75_describe", "description": "Every configurable setting path with its type/range, the macro grammar and the key names. Call this before changing settings.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "air75_get", "description": "Read live keyboard state. `path` is a dotted prefix such as 'mac.layers.0', 'mac.lighting', 'sleep'; omit for everything (large).",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "air75_set", "description": "Change settings. `changes` maps dotted paths to values, e.g. {\"mac.layers.0.capslock\": \"KC_ESCAPE\", \"mac.lighting.backlight.brightness\": 50}. Values are validated; the keyboard state is backed up first so air75_undo can revert. In the macros/tap_dance/toggle/socd tables, setting one entry leaves the others alone and null deletes an entry.",
     "inputSchema": {"type": "object", "properties": {"changes": {"type": "object"}}, "required": ["changes"]}},
    {"name": "air75_keycodes", "description": "Search keycode names (case-insensitive substring), e.g. 'media', 'BLE', 'F1'.",
     "inputSchema": {"type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"]}},
    {"name": "air75_key_events", "description": "Listen for physical key presses for `seconds` (default 5, max 20) and report which keys were pressed. Useful to identify a key's name.",
     "inputSchema": {"type": "object", "properties": {"seconds": {"type": "number"}}}},
    {"name": "air75_undo", "description": "Restore the state saved before the most recent change (or a named backup from air75_backups).",
     "inputSchema": {"type": "object", "properties": {"backup": {"type": "string"}}}},
    {"name": "air75_backups", "description": "List automatic backups (newest last).", "inputSchema": {"type": "object", "properties": {}}},
]


def _dig(d, path):
    for part in [p for p in path.split(".") if p]:
        if not isinstance(d, dict) or part not in d:
            raise KeyError(f"no such path: {path}")
        d = d[part]
    return d


def unflatten(changes: dict) -> dict:
    out = {}
    for key, val in changes.items():
        cur = out
        parts = key.split(".")
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
            if not isinstance(cur, dict):
                raise ValueError(f"conflicting paths at {key}")
        cur[parts[-1]] = val
    return out


def _seconds(v) -> float:
    s = float(v)
    return 5.0 if s != s else max(0.0, min(s, 20.0))  # NaN would never end the listening loop


def call(name: str, a: dict):
    if name == "air75_status":
        from .cli import status_lines
        return "\n".join(status_lines(state.read()))
    if name == "air75_describe":
        return schema.describe()
    if name == "air75_get":
        s = state.read()
        if "error" in s:
            raise RuntimeError(s["error"])
        return _dig(s, a.get("path") or "")
    if name == "air75_set":
        changes = state.apply(unflatten(a["changes"]))
        return {"changed": changes or "nothing to change (already set)"}
    if name == "air75_keycodes":
        pat = a["pattern"].lower()
        return sorted(n for n, c in nk.KC.items() if pat in n.lower() and c not in nk.DANGEROUS_KEYCODES)[:200]
    if name == "air75_key_events":
        with paths.device_lock(), nk.Air75() as k:
            return k.watch_keys(_seconds(a.get("seconds", 5)))
    if name == "air75_backups":
        return paths.backups()[-30:]
    if name == "air75_undo":
        return state.undo(a.get("backup"))
    raise ValueError(f"unknown tool {name}")


def serve():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(msg, dict):
            continue
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if mid is None:
            continue  # notification
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "air75ctl", "version": "0.1.0"},
                          "instructions": "Configures a NuPhy Air75 V3 keyboard connected by USB cable. "
                                          "Call air75_describe first; change settings with air75_set; air75_undo reverts."}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    out = call(params["name"], params.get("arguments") or {})
                    text = out if isinstance(out, str) else json.dumps(out, indent=1)
                    result = {"content": [{"type": "text", "text": text}], "isError": False}
                except Exception as e:
                    result = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
            else:
                sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}) + "\n")
                sys.stdout.flush()
                continue
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
        except Exception as e:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)}}) + "\n")
        sys.stdout.flush()
