"""Minimal ctypes binding to libhidapi (no third-party Python packages).

Devices are always opened NON-exclusively so macOS keeps delivering the
mouse/keyboard input to the system while we talk to the config channel.
"""
from __future__ import annotations

from collections import namedtuple

_lib = None  # libhidapi, loaded on first use (see _get_lib)
_ubyte = None  # ctypes.c_ubyte, set together with _lib


def _load(ctypes):
    import ctypes.util
    for cand in ("/opt/homebrew/lib/libhidapi.dylib", "/usr/local/lib/libhidapi.dylib",
                 ctypes.util.find_library("hidapi")):
        if cand:
            try:
                return ctypes.CDLL(cand)
            except OSError:
                continue
    raise OSError("libhidapi not found (brew install hidapi)")


def _get_lib():
    """Load libhidapi, declare its functions, run hid_init and switch off exclusive
    open -- once, on the first real use. Importing this module costs nothing, and
    every caller goes through here, so no device can be opened before the
    non-exclusive flag is set."""
    global _lib, _ubyte
    if _lib is not None:
        return _lib
    import ctypes
    from ctypes import POINTER, c_char_p, c_int, c_size_t, c_ubyte, c_ushort, c_void_p, c_wchar_p

    class _Info(ctypes.Structure):
        pass

    _Info._fields_ = [
        ("path", c_char_p), ("vendor_id", c_ushort), ("product_id", c_ushort),
        ("serial_number", c_wchar_p), ("release_number", c_ushort),
        ("manufacturer_string", c_wchar_p), ("product_string", c_wchar_p),
        ("usage_page", c_ushort), ("usage", c_ushort), ("interface_number", c_int),
        ("next", POINTER(_Info)), ("bus_type", c_int),
    ]
    lib = _load(ctypes)
    lib.hid_init.restype = c_int
    lib.hid_enumerate.restype = POINTER(_Info)
    lib.hid_enumerate.argtypes = [c_ushort, c_ushort]
    lib.hid_free_enumeration.argtypes = [POINTER(_Info)]
    lib.hid_open_path.restype = c_void_p
    lib.hid_open_path.argtypes = [c_char_p]
    lib.hid_close.argtypes = [c_void_p]
    lib.hid_write.argtypes = [c_void_p, POINTER(c_ubyte), c_size_t]
    lib.hid_read_timeout.argtypes = [c_void_p, POINTER(c_ubyte), c_size_t, c_int]
    lib.hid_send_feature_report.argtypes = [c_void_p, POINTER(c_ubyte), c_size_t]
    lib.hid_get_feature_report.argtypes = [c_void_p, POINTER(c_ubyte), c_size_t]
    lib.hid_error.restype = c_wchar_p
    lib.hid_error.argtypes = [c_void_p]
    lib.hid_init()
    if hasattr(lib, "hid_darwin_set_open_exclusive"):
        lib.hid_darwin_set_open_exclusive.argtypes = [c_int]
        lib.hid_darwin_set_open_exclusive(0)
    _ubyte = c_ubyte
    _lib = lib  # published last: a caller never sees a half-initialised library
    return lib


class HIDError(OSError):
    pass


class DeviceInfo(namedtuple("DeviceInfo", "path vendor_id product_id serial release manufacturer "
                                             "product usage_page usage interface")):
    __slots__ = ()

    def __str__(self):
        return (f"{self.vendor_id:04x}:{self.product_id:04x} if{self.interface} "
                f"up=0x{self.usage_page:04x} u=0x{self.usage:02x} {self.product!r}")


def enumerate(vid: int = 0, pid: int = 0) -> list[DeviceInfo]:
    _lib = _get_lib()
    head = _lib.hid_enumerate(vid, pid)
    out, cur = [], head
    while cur:
        c = cur.contents
        out.append(DeviceInfo(c.path, c.vendor_id, c.product_id, c.serial_number,
                              c.release_number, c.manufacturer_string, c.product_string,
                              c.usage_page, c.usage, c.interface_number))
        cur = c.next
    _lib.hid_free_enumeration(head)
    return out


class Device:
    def __init__(self, info_or_path):
        self.info = info_or_path if isinstance(info_or_path, DeviceInfo) else None
        path = self.info.path if self.info else info_or_path
        _lib = _get_lib()
        self._h = _lib.hid_open_path(path)
        if not self._h:
            raise HIDError(f"cannot open {path!r}: {_lib.hid_error(None)}")

    def close(self):
        if self._h:
            _get_lib().hid_close(self._h)
            self._h = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _err(self, what):
        return HIDError(f"{what} failed: {_get_lib().hid_error(self._h)}")

    @staticmethod
    def _buf(data: bytes):
        _get_lib()
        return (_ubyte * len(data)).from_buffer_copy(data)

    def write(self, data: bytes, report_id: int = 0) -> None:
        raw = bytes([report_id]) + bytes(data)
        if _get_lib().hid_write(self._h, self._buf(raw), len(raw)) < 0:
            raise self._err("write")

    def read(self, size: int = 64, timeout_ms: int = 500) -> bytes | None:
        lib = _get_lib()
        buf = (_ubyte * size)()
        n = lib.hid_read_timeout(self._h, buf, size, timeout_ms)
        if n < 0:
            raise self._err("read")
        return bytes(buf[:n]) if n else None

    def drain(self) -> int:
        n = 0
        while self.read(256, 1) is not None:
            n += 1
        return n

    def send_feature(self, data: bytes, report_id: int = 0) -> None:
        raw = bytes([report_id]) + bytes(data)
        if _get_lib().hid_send_feature_report(self._h, self._buf(raw), len(raw)) < 0:
            raise self._err("send_feature")

    def get_feature(self, size: int, report_id: int = 0) -> bytes:
        lib = _get_lib()
        buf = (_ubyte * (size + 1))()
        buf[0] = report_id
        n = lib.hid_get_feature_report(self._h, buf, size + 1)
        if n < 0:
            raise self._err("get_feature")
        return bytes(buf[1:n])
