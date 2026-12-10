"""Small HID helpers shared by all drivers."""
import ctypes
from ctypes import wintypes

import hid

CORSAIR_VID = 0x1B1C

_hid = ctypes.WinDLL("hid")
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateFileW.restype = wintypes.HANDLE


class _Caps(ctypes.Structure):
    _fields_ = [
        ("Usage", ctypes.c_ushort), ("UsagePage", ctypes.c_ushort),
        ("InputReportByteLength", ctypes.c_ushort), ("OutputReportByteLength", ctypes.c_ushort),
        ("FeatureReportByteLength", ctypes.c_ushort), ("Reserved", ctypes.c_ushort * 17),
        ("Other", ctypes.c_ushort * 10),
    ]


def report_lengths(path):
    """Return (input_len, output_len) in bytes, including the report-id byte."""
    handle = _k32.CreateFileW(path.decode() if isinstance(path, bytes) else path, 0, 3, None, 3, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return 0, 0
    try:
        pre = ctypes.c_void_p()
        if not _hid.HidD_GetPreparsedData(handle, ctypes.byref(pre)):
            return 0, 0
        caps = _Caps()
        _hid.HidP_GetCaps(pre, ctypes.byref(caps))
        _hid.HidD_FreePreparsedData(pre)
        return caps.InputReportByteLength, caps.OutputReportByteLength
    finally:
        _k32.CloseHandle(handle)


def find(vid, pid, *, interface=None, usage_page=None, usage=None):
    """Return hid.enumerate() entries matching the filters."""
    out = []
    for d in hid.enumerate(vid, pid):
        if interface is not None and d["interface_number"] != interface:
            continue
        if usage_page is not None and d["usage_page"] != usage_page:
            continue
        if usage is not None and d["usage"] != usage:
            continue
        out.append(d)
    return out


def open_path(path):
    dev = hid.device()
    dev.open_path(path)
    return dev


def parse_color(text):
    text = text.strip().lstrip("#")
    if len(text) != 6:
        raise ValueError(f"colour must be RRGGBB hex, got {text!r}")
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
