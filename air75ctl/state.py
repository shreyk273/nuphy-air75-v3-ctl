"""Declarative state: read the whole keyboard into a plain dict, diff, and apply.

`read()` returns everything configurable; `apply(desired)` writes only what differs and
returns the list of changes. Read-only facts live under "info" and are ignored by apply.
"""
from __future__ import annotations

import json
import os
import re

from . import nuphy as nk
from . import paths, schema

OPEN = nk.Air75  # how the keyboard is opened (the tests replace this)

TABLES = ("macros", "tap_dance", "toggle", "socd")
_TABLE_RE = re.compile(r"(mac|win)\.(macros|tap_dance|toggle|socd)\.(\d+)(\..*)?$")


def flatten(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            out.update(flatten(v, key))
        else:
            out[key] = v
    return out


def _same(a, b, key: str = "color") -> bool:
    """Equal; colours within a few steps count as equal (the firmware stores HSV and
    reads back e.g. 00ff8a for 00ff88)."""
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if a == b:
        return True
    if key.endswith("color") and isinstance(a, str) and isinstance(b, str) and len(a) == len(b) == 6:
        try:
            return nk.same_color(bytes.fromhex(a), bytes.fromhex(b))
        except ValueError:
            return False
    return False


def diff(current: dict, desired: dict, exact: bool = False) -> dict:
    """{path: (current, desired)} for every desired leaf that differs. A desired null means
    "absent". With exact=True, entries the keyboard has in a table (macros, tap dance, ...) that
    the desired table lacks are differences too."""
    cur, des = flatten(current), flatten(desired)
    out = {}
    for k, v in des.items():
        if k.startswith("info.") or ".info." in k or ".per_key." in k:
            continue
        if v is None:
            have = {c: x for c, x in cur.items() if c == k or c.startswith(k + ".")}
            if have:
                out[k] = (have.get(k, "present"), None)
        elif not _same(cur.get(k), v, k):
            out[k] = (cur.get(k), v)
    if exact:
        tables = {(mode, kind) for mode in nk.MODES for kind in TABLES if kind in desired.get(mode, {})}
        wanted = {(m.group(1), m.group(2), m.group(3)) for m in map(_TABLE_RE.match, des) if m}
        for c, x in cur.items():
            m = _TABLE_RE.match(c)
            if m and (m.group(1), m.group(2)) in tables and (m.group(1), m.group(2), m.group(3)) not in wanted:
                out[f"{m.group(1)}.{m.group(2)}.{m.group(3)}"] = (x, None)
    return out


class Changes(list):
    """What apply returns: the lines to show. `real` holds only the lines for values that
    were written; `refused` the leaf paths that were not stored (a refused keycode, a lighting
    field the firmware did not take)."""

    def __init__(self, real=(), notes=(), refused=()):
        super().__init__([*real, *notes])
        self.real, self.refused = list(real), set(refused)


def read_device(k: nk.Air75) -> dict:
    out = {"info": {"model": "NuPhy Air75 V3", "firmware": k.firmware(), "active_mode": k.current_mode()},
           "sleep": k.sleep()}
    for mi, mode in enumerate(nk.MODES):
        layers = []
        for li in range(k.layers_per_mode):
            codes = k.layer(mi * k.layers_per_mode + li)
            layers.append({lbl: nk.kc_name(codes[key["matrixIndex"]]) for lbl, key in nk.KEY_BY_LABEL.items()})
        out[mode] = {"name": k.mode_name(mi), "layers": {str(i): l for i, l in enumerate(layers)},
                     "lighting": k.light(mi), "settings": k.func(mi),
                     "macros": {str(i): v for i, v in k.macros(mi).items()},
                     "tap_dance": {str(i): v for i, v in k.tap_dances(mi).items()},
                     "toggle": {str(i): v for i, v in k.toggles(mi).items()},
                     "socd": {str(i): v for i, v in k.socds(mi).items()}}
    return out


def _led_of(label: str) -> int:
    return nk.KEY_BY_LABEL[label]["led"] if label in nk.KEY_BY_LABEL else int(label)


MACRO_ACTIONS = (2048 - 64 - 4) // 4  # one mode's macro area: 32 pointers, 4 bytes per action, end marker


def _macro_table(have: dict, patch: dict, exact: bool) -> dict:
    table = {} if exact else dict(have)
    for i, v in patch.items():
        if v is None:
            table.pop(str(i), None)
        else:
            table[str(i)] = v
    return table


def check(cur: dict, desired: dict, exact: bool = False):
    """Raise ValidationError for a patch that is valid on its own but cannot be stored on top of
    what the keyboard holds. Called before the first write."""
    for mode in nk.MODES:
        d, have = desired.get(mode) or {}, cur[mode]
        if "macros" in d:
            n = sum(len(nk.macro_actions(v)) for v in _macro_table(have["macros"], d["macros"], exact).values())
            if n > MACRO_ACTIONS:
                raise schema.ValidationError(f"{mode}.macros: {n} key actions in total, "
                                             f"the keyboard holds {MACRO_ACTIONS} per mode")
        for i, v in (d.get("tap_dance") or {}).items():
            rec = {**have["tap_dance"].get(str(i), {}), **(v or {})}
            if v is not None and {nk.kc_code(rec.get(f, "KC_NO")) for f in ("tap", "double", "hold")} in ({0}, {0xFFFF}):
                raise schema.ValidationError(f"{mode}.tap_dance.{i}: needs at least one of tap / double / "
                                             "hold that is not KC_NO (set the slot to null to delete it)")
        for i, v in (d.get("socd") or {}).items():
            if v is not None and "key" not in v and str(i) not in have["socd"]:
                raise schema.ValidationError(f"{mode}.socd.{i}: a new slot needs `key`")


def apply_device(k: nk.Air75, desired: dict, exact: bool = False, force: bool = False,
                 cur: dict | None = None) -> Changes:
    """exact=False: table entries (macros, tap dance, toggle, socd) are merged, null deletes.
    exact=True (restore): each table present in `desired` becomes exactly that table.
    `cur`: what read_device just returned for this handle, to save reading it all again."""
    cur = cur or read_device(k)
    check(cur, desired, exact)
    changes = diff(cur, desired, exact=exact)
    notes: list[str] = []
    refused: set[str] = set()
    if any(c.startswith("sleep.") for c in changes):
        k.set_sleep(**{**cur["sleep"], **desired["sleep"]})
    for mi, mode in enumerate(nk.MODES):
        d = desired.get(mode)
        if not d:
            continue
        pre = mode + "."
        if d.get("name") is not None and d["name"] != cur[mode]["name"]:
            k.set_mode_name(mi, d["name"])
        for li, keys in d.get("layers", {}).items():
            for lbl, name in keys.items():
                if cur[mode]["layers"][str(li)].get(lbl) == name:
                    continue
                try:
                    k.set_key(mi * k.layers_per_mode + int(li), nk.KEY_BY_LABEL[lbl]["matrixIndex"],
                              nk.kc_code(name), force=force)
                except nk.NuphyError as e:
                    refused.add(f"{pre}layers.{li}.{lbl}")
                    notes.append(f"{pre}layers.{li}.{lbl}: REFUSED ({e})")
        light = {z: v for z, v in d.get("lighting", {}).items() if z != "per_key"}
        if any(c.startswith(pre + "lighting.") for c in changes):
            try:
                for f in k.set_light(mi, light):
                    refused.add(f"{pre}lighting.{f}")
                    notes.append(f"{pre}lighting.{f}: NOT ACCEPTED by the keyboard firmware")
            except nk.NuphyError as e:
                refused.update(c for c in changes if c.startswith(pre + "lighting."))
                notes.append(f"{pre}lighting: REFUSED ({e})")
        pk = d.get("lighting", {}).get("per_key")
        if pk:
            k.set_led_colors({_led_of(l): c for l, c in pk.items()}, mi)
            notes.append(f"{pre}lighting.per_key: {len(pk)} key colour(s) written (until the keyboard powers off)")
        if any(c.startswith(pre + "settings.") for c in changes):
            k.set_func(mi, **{f: v for f, v in d["settings"].items() if cur[mode]["settings"].get(f) != v})
        if "macros" in d and any(c.startswith(pre + "macros.") for c in changes):
            table = _macro_table(cur[mode]["macros"], d["macros"], exact)
            k.set_macros(mi, {int(i): v for i, v in table.items()})
        for kind, setter in (("tap_dance", k.set_tap_dance), ("toggle", k.set_toggle), ("socd", k.set_socd)):
            if kind not in d or not any(c.startswith(f"{pre}{kind}.") for c in changes):
                continue
            have = cur[mode][kind]
            for i, v in d[kind].items():
                i = str(i)
                if v is None:
                    if i in have:
                        setter(mi, int(i), None)
                elif isinstance(v, dict):
                    rec = {**have.get(i, {}), **v}
                    if rec != have.get(i):
                        if kind == "tap_dance":
                            rec = {"tap": "KC_NO", "double": "KC_NO", "hold": "KC_NO", "delay_ms": 200, **rec}
                        setter(mi, int(i), **rec)
                elif have.get(i) != v:
                    setter(mi, int(i), v)
            if exact:
                for i in have:
                    if i not in {str(x) for x in d[kind]}:
                        setter(mi, int(i), None)
    return Changes([f"{c}: {a!r} -> {b!r}" for c, (a, b) in changes.items() if c not in refused], notes, refused)


def strip_info(st: dict) -> dict:
    """Only the settable part of a state document (drops read-only info)."""
    if not isinstance(st, dict) or "error" in st:
        raise ValueError("not a keyboard state document")
    return {k: v for k, v in st.items() if k != "info"}


def read() -> dict:
    """Everything the keyboard reports, or {"error": ...} when it cannot be read."""
    with paths.device_lock():
        try:
            k = OPEN()
        except Exception as e:
            return {"error": str(e)}
        try:
            return read_device(k)
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
        finally:
            k.close()


def _close(dev):
    try:
        dev.close()
    except Exception:
        pass


def apply(desired: dict, exact: bool = False, reason: str = "pre-apply") -> Changes:
    """Validate, back up, and write the differences.

    The keyboard is read first, and a backup of it is written (`<time>-<reason>.json`) if
    anything is going to change. If a write then fails part-way, the keyboard is put back as it
    was (and the backup is removed again: it would only record the live state). If it cannot be
    put back either, the error says so and names the backup.

    Returns the lines to show; `.real` holds only those for something written."""
    schema.validate(desired)
    desired = schema.normalize(desired)
    if not desired:
        return Changes()
    with paths.device_lock():
        k = OPEN()
        try:
            before = read_device(k)
            snap = strip_info(before)
            check(before, desired, exact)
            saved = paths.backup(snap, reason) if diff(before, desired, exact=exact) else None
            try:
                done = apply_device(k, desired, exact=exact, cur=before)
            except Exception as e:
                k = _put_back(k, snap, saved, e)
                if saved:  # put back, nothing written: the backup equals the live state
                    os.remove(saved)
                raise
            if saved and not done.real:  # everything was refused: a backup of no change would only shadow undo
                os.remove(saved)
            return done
        finally:
            _close(k)


def _put_back(k, snap, saved, err):
    """A write failed part-way: restore the keyboard from what was read before. One more try on
    a newly opened handle (the old one is dead after an unplug or sleep); if that fails too, say so.
    Returns the handle in use, for the caller to close."""
    try:
        apply_device(k, snap, exact=True)
        return k
    except Exception:
        pass
    _close(k)
    try:
        k = OPEN()
        apply_device(k, snap, exact=True)
        return k
    except Exception as e:
        raise RuntimeError(
            f"the change failed ({type(err).__name__}: {err}) and the keyboard could not be put back "
            f"({type(e).__name__}: {e}), so it may be partly configured. " + (
                f"Its previous state is saved in {saved}; reconnect it and run `air75ctl undo {os.path.basename(saved)}`"
                if saved else "Reconnect it and check it with `air75ctl get`")) from err


def restore(snapshot: dict, reason: str = "pre-undo") -> Changes:
    """Put the keyboard back exactly as in a snapshot (tables become exactly the snapshot's
    tables). The state it replaces is backed up under `reason`."""
    return apply(strip_info(snapshot), exact=True, reason=reason)


def undo_pick(files: list[str]) -> str | None:
    """Which backup `undo` restores: the newest change not undone yet. A change is a pre-apply
    backup or the pre-restore backup of a named restore. Each undo leaves a pre-undo backup
    behind, which cancels the change before it, so repeated undo walks back."""
    skip = 0
    for f in reversed(files):
        if "pre-undo" in f:
            skip += 1
        elif "pre-apply" in f or "pre-restore" in f:
            if not skip:
                return f
            skip -= 1
    return None


def undo(backup: str | None = None) -> dict:
    """Restore the named backup, or else the newest change not undone yet. A plain undo whose
    backup already matches the keyboard changes nothing and leaves no pre-undo marker, so it is
    passed over for the next older one instead of being picked again for ever."""
    files = paths.backups()
    if backup is not None and backup not in files:
        raise ValueError(f"no backup named {backup!r} (see `air75ctl backups`)")
    pick, last, changed = backup or undo_pick(files), None, []
    while pick and pick in files:
        with open(os.path.join(paths.BACKUPS, pick)) as f:
            snap = json.load(f)
        changed = restore(snap, reason="pre-restore" if backup else "pre-undo")
        if backup or changed.real:
            return {"restored_from": pick, "changed": list(changed) or "nothing to change"}
        last, files = pick, files[:files.index(pick)]
        pick = undo_pick(files)
    if last is None:
        raise ValueError("no backup to restore")
    return {"restored_from": last, "changed": list(changed) or "nothing to change"}
