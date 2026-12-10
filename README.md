# nuphy-air75-v3-ctl

A command line tool to configure the NuPhy Air75 V3 keyboard without the NuPhy app.
It talks to the keyboard directly over USB HID. It is written in Python with only the standard library,
plus the hidapi C library.

It is not an official NuPhy product and is not affiliated with NuPhy.

## Supported hardware and systems

- NuPhy Air75 V3, ANSI layout (USB ID 19F5:1028), connected by its USB cable.
- macOS. It was developed and used on macOS only.
- Python 3.10 or newer.

The keyboard can only be configured over the cable. Its 2.4 GHz dongle and Bluetooth do not pass
configuration commands. Other NuPhy models and the ISO and JIS layouts are not supported.

## Install

Install hidapi:

```sh
brew install hidapi
```

Then either install the command with pipx:

```sh
pipx install git+https://github.com/shreyk273/nuphy-air75-v3-ctl
```

or run it from a clone without installing:

```sh
git clone https://github.com/shreyk273/nuphy-air75-v3-ctl
cd nuphy-air75-v3-ctl
python3 -m air75ctl status
```

Quit the NuPhy web app before you use this tool. If the tool says the geometry reply is unexpected,
unplug the keyboard and plug it in again.

## Commands

```
air75ctl status                  one-line summary
air75ctl get [PATH]              current settings as JSON, e.g. get mac.lighting
air75ctl set PATH=VALUE ...      change settings
air75ctl describe                every setting, its type and range
air75ctl keycodes PATTERN        search keycode names
air75ctl dump [-o FILE]          the whole configuration as one JSON file
air75ctl diff FILE               what apply would change
air75ctl apply FILE              write only what differs from FILE
air75ctl keys [SECONDS]          print the name of each key you press
air75ctl undo [BACKUP]           revert the last change
air75ctl backups                 list backups
air75ctl doctor                  check hidapi and the connection
air75ctl ui [--port N]           control panel at http://127.0.0.1:8765/
air75ctl mcp                     MCP server on stdio, for AI tools
```

The keyboard has two modes, `mac` and `win`, chosen by the switch on its side. Each mode has its own
four layers (0 is the base layer, 1 to 3 are Fn layers), lighting, settings and macros.

Examples:

```sh
air75ctl set mac.layers.0.capslock=KC_ESCAPE
air75ctl set mac.layers.1.f1=KC_MEDIA_PLAY_PAUSE
air75ctl set mac.lighting.backlight.effect=static mac.lighting.backlight.color=ffffff
air75ctl set mac.lighting.backlight.brightness=40
air75ctl set mac.macros.0='["tap:a","delay:50","tap:b"]' mac.layers.1.f12='MACRO(0)'
air75ctl set sleep.light_off_minutes=10
air75ctl keys 10
```

Values are JSON or plain strings. Run `air75ctl describe` for every path. Key names come from
`air75ctl get mac.layers.0` or `air75ctl keys`. In the `macros`, `tap_dance`, `toggle` and `socd` tables,
setting one entry leaves the others alone, and `null` deletes an entry.

## How changes work

The tool changes nothing unless you run a command that writes. Before each change it saves the keyboard's
current settings in `~/.config/air75ctl/backups/`, and `undo` puts them back. Values are checked before
anything is sent; an unknown path or a value out of range is an error. Only fields that differ are written.
If a write fails part way, the tool tries to restore the previous settings.

The control panel and the MCP server use the same code and the same checks.

## Known limits

- Configuration works over the USB cable only.
- The keyboard does not report its battery level, connection mode or polling rate.
- Lighting colours are only taken for the mode the switch is in. For the other mode, side light brightness
  moves in steps of 20. Side light speed is often refused by the firmware. The tool reports such values
  as not accepted.
- Per-key colours (`lighting.per_key`, shown with the `per_key` backlight effect) are kept in the keyboard's
  RAM and are lost when it powers off.
- Shape lighting needs keyboard firmware 1.0.17.6 or later.
- `sleep.light_off_minutes=0` means lights off at once, not never.
- Firmware update, bootloader entry, factory reset and keycodes that reset the keyboard are blocked.
  A reset keycode can only stay where the factory keymap already has it.

## Risk

Settings are written to the keyboard's own flash memory. This is done at your own risk. Each changed
lighting field costs a flash erase, so do not script lighting changes in a loop. The protocol was worked out
from the vendor's web app and tested on one keyboard, not from NuPhy documentation. Protocol notes are in
`docs/protocol.md`.

## Tests

```sh
python3 -m unittest discover tests
```

The tests use a simulated keyboard and never open a real device.

## License

MIT. See `LICENSE`.
