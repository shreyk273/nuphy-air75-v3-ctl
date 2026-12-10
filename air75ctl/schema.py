"""Every configurable path, its type and allowed values. Used to validate changes
(so a typo is an error, not a silent no-op), to rewrite values into the exact form the
keyboard reads back (so a diff never shows a spelling difference), and to describe the
settings to scripts and agents."""
from __future__ import annotations

import copy
import re

from . import nuphy as nk

KEY = "|".join(re.escape(l) for l in nk.KEY_BY_LABEL)
LIT_KEY = "|".join(re.escape(l) for l, k in nk.KEY_BY_LABEL.items() if k["led"] is not None)
HEX = ("color", "rrggbb hex")
N = r"([0-9]|[12][0-9]|3[01])"


def _i(lo, hi):
    return ("int", lo, hi)


def _e(*vals):
    return ("enum", list(vals))


_M = r"(mac|win)\."
KEYBOARD = [
    (r"sleep\.enabled", ("bool",), "auto sleep"),
    (r"sleep\.(light_off_minutes|deep_sleep_minutes)", _i(0, 127), ""),
    (_M + r"name", ("str", 55), "display name of the mode"),
    (_M + rf"layers\.[0-3]\.({KEY})", ("keycode", "layer"), "layer 0 = base, 1-3 = Fn layers; see keycodes"),
    (_M + r"lighting\.backlight\.effect", _e(*nk.BACKLIGHT_R), ""),
    (_M + r"lighting\.(backlight|side)\.brightness", _i(0, 100), ""),
    (_M + r"lighting\.(backlight|side|shape)\.speed", _i(0, 4), "4 = fastest; side-light speed is often refused by the firmware"),
    (_M + r"lighting\.backlight\.direction", _i(0, 1), ""),
    (_M + r"lighting\.(backlight|side)\.rainbow", ("bool",), "multicolour instead of the single colour"),
    (_M + r"lighting\.(backlight|side|shape)\.color", HEX, "only taken for the mode the switch is in"),
    (_M + r"lighting\.side\.effect", _e(*nk.SIDE_R), "20-LED side light bar"),
    (_M + r"lighting\.shape\.shape", _e(*nk.SHAPES), "needs firmware 1.0.17.6+"),
    (_M + rf"lighting\.per_key\.({LIT_KEY}|[0-9]|[1-7][0-9]|8[0-3])", HEX, "per-key colour (key name or key LED index 0-83); shown when backlight effect is 'per_key'"),
    (_M + r"settings\.debounce", _e(*nk.DEBOUNCE_R), ""),
    (_M + r"settings\.disable_(win_key|alt_f4|alt_tab)", ("bool",), ""),
    (_M + rf"macros\.{N}", ("kbmacro",), "bind with keycode MACRO(n); null deletes"),
    (_M + rf"tap_dance\.{N}", ("null",), "null deletes the slot"),
    (_M + rf"tap_dance\.{N}\.(tap|double|hold)", ("keycode",), "bind with TD(n)"),
    (_M + rf"tap_dance\.{N}\.delay_ms", _i(0, 5000), ""),
    (_M + rf"toggle\.{N}", ("keycode", "nullable", "key"), "key that latches on/off; bind with TGL(n); null deletes"),
    (_M + rf"socd\.{N}", ("null",), "null deletes the slot"),
    (_M + rf"socd\.{N}\.key", ("keycode", "key"), "bind with SOCD(n)"),
    (_M + rf"socd\.{N}\.(partner|flag)", _i(0, 255), ""),
]
RULES = KEYBOARD

MACRO_GRAMMAR = "macro steps: down:KEY up:KEY tap:KEY delay:MS   (keys: 8-bit keycode names, e.g. a, enter, left_gui, audio_mute)"


class ValidationError(ValueError):
    pass


def _check(spec, v, path):
    kind = spec[0]

    def bad(msg):
        raise ValidationError(f"{path}: {msg} (got {v!r})")

    if kind == "readonly":
        return
    if v is None:
        if kind == "null" or kind == "kbmacro" or (kind == "keycode" and "nullable" in spec):
            return
        bad("null is not allowed here")
    if kind == "null":
        bad("expected an object or null")
    if kind == "bool":
        if not isinstance(v, bool):
            bad("expected true/false")
    elif kind in ("int", "float"):
        if isinstance(v, bool) or not isinstance(v, (int, float) if kind == "float" else int):
            bad(f"expected {kind}")
        if not spec[1] <= v <= spec[2]:
            bad(f"must be {spec[1]}..{spec[2]}")
    elif kind == "enum":
        if v not in spec[1] or isinstance(v, bool):
            bad(f"must be one of {spec[1]}")
    elif kind == "str":
        if not isinstance(v, str) or len(v.encode()) > spec[1] or "\x00" in v:
            bad(f"expected text up to {spec[1]} bytes")
    elif kind == "color":
        if not (isinstance(v, str) and re.fullmatch(r"[0-9a-fA-F]{6}", v)):
            bad("expected rrggbb")
    elif kind == "keycode":
        if not isinstance(v, str):
            bad("expected a keycode name such as KC_A (digits are KC_1..KC_0)")
        try:
            code = nk.kc_code(v)
            if nk.kc_code(nk.kc_name(code)) != code:
                raise ValueError("it does not read back as itself")
        except Exception as e:
            bad(f"unknown keycode: {e}")
        if "key" in spec and code in (0, 0xFFFF):
            bad("this slot needs a real key (the keyboard reads KC_NO here as an empty slot; null deletes it)")
        if code in nk.DANGEROUS_KEYCODES and "layer" not in spec:
            bad("this keycode reboots or wipes the keyboard and is not allowed")
        # on keymap layers a reset keycode is accepted only where the factory keymap has it; the driver checks that
    elif kind == "kbmacro":
        if not (isinstance(v, list) and v and all(isinstance(s, str) and ":" in s for s in v)):
            bad("expected a list of steps like 'down:a'")
        if any(s.startswith("delay:") and not s[6:].isdigit() for s in v):
            bad("a delay is a whole number of milliseconds")
        try:
            if not nk.macro_actions(v):
                bad("macro has no key actions")
        except ValueError as e:
            bad(str(e))


def _leaves(d, prefix=""):
    for k, v in d.items():
        p = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            if not v and not p.endswith((".macros", ".tap_dance", ".toggle", ".socd", ".per_key")):
                raise ValidationError(f"{p}: empty object")
            yield from _leaves(v, p)
        else:
            yield p, v


def validate(desired: dict):
    """Raise ValidationError for unknown paths or bad values."""
    if not isinstance(desired, dict):
        raise ValidationError("expected an object of keyboard settings")
    for path, v in _leaves(desired, ""):
        if path.startswith("info.") or path == "info":
            continue
        for pat, spec, _ in RULES:
            if re.fullmatch(pat, path):
                _check(spec, v, path)
                break
        else:
            raise ValidationError(f"{path}: no such setting (see `air75ctl describe`)")


def normalize(desired: dict) -> dict:
    """Rewrite a validated document into exactly what the keyboard reads back, so that
    comparing desired with live state never differs by spelling alone."""
    k = copy.deepcopy(desired)
    name = lambda v: nk.kc_name(nk.kc_code(v))
    for mode in nk.MODES:
        K = k.get(mode, {})
        for keys in K.get("layers", {}).values():
            for lbl in keys:
                keys[lbl] = name(keys[lbl])
        for i, v in K.get("toggle", {}).items():
            if v is not None:
                K["toggle"][i] = name(v)
        for rec in K.get("tap_dance", {}).values():
            for f in ("tap", "double", "hold"):
                if rec and f in rec:
                    rec[f] = name(rec[f])
        for rec in K.get("socd", {}).values():
            if rec and "key" in rec:
                rec["key"] = name(rec["key"])
        for i, steps in K.get("macros", {}).items():
            if steps is not None:
                K["macros"][i] = nk.canonical_macro(steps)
        for zone in ("backlight", "side", "shape"):
            L = K.get("lighting", {}).get(zone, {})
            if "color" in L:
                L["color"] = L["color"].lower()
        pk = K.get("lighting", {}).get("per_key")
        if pk:
            K["lighting"]["per_key"] = {lbl: c.lower() for lbl, c in pk.items()}
    return k


def describe() -> dict:
    def fmt(spec):
        k = spec[0]
        if k in ("int", "float"):
            return f"{k} {spec[1]}..{spec[2]}"
        if k == "enum":
            return "one of: " + ", ".join(map(str, spec[1]))
        return {"bool": "true|false", "color": "rrggbb", "keycode": "keycode name", "kbmacro": "list of macro steps",
                "str": "text", "readonly": "read-only", "null": "null"}[k]
    tidy = lambda pat: pat.replace("\\.", ".").replace(LIT_KEY, "KEY").replace(KEY, "KEY") \
        .replace(N, "N").replace("(mac|win)", "MODE").replace("|[0-9]|[1-7][0-9]|8[0-3]", "|LED")
    return {
        "paths": [{"path": tidy(p), "type": fmt(s), "note": n} for p, s, n in RULES if s[0] not in ("readonly", "null")],
        "macro_grammar": MACRO_GRAMMAR,
        "keys": list(nk.KEY_BY_LABEL),
        "modes": "mac / win follow the physical mode switch; each has its own layers, lighting, settings, macros",
        "tables": "macros, tap_dance, toggle, socd: setting one entry leaves the others alone; set an entry to null to delete it",
        "keycodes": "KC_A.. KC_F24, KC_LEFT_GUI.., KC_AUDIO_*, KC_MEDIA_*, MO(1-3), MACRO(n), TD(n), TGL(n), SOCD(n), "
                    "KC_TRANSPARENT (fall through), KC_NO, NuPhy: LNK_USB LNK_RF LNK_BLE1-3 MAC_* WIN_* SIDE_* BAT_SHOW FN_REVERSE ...; "
                    "search with `air75ctl keycodes PATTERN`",
    }
