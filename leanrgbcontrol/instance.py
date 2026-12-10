"""The routines that create named mutexes (single instance, running commands), for the app and its tools.

Imports nothing of the app, so the read-only tools can use it without loading the tray app's
modules. The callers pass the names, read from `names` when they are called.
"""
import ctypes
from ctypes import wintypes

MADE = "made"          # created; the caller holds the handle
EXISTS = "exists"      # someone else holds it; no handle kept
FAILED = "failed"      # could not be created or opened; never taken for "I am the first"

_ERROR_ALREADY_EXISTS = 183
# The mutex's security descriptor:
#   (A;;0x1F0001;;;IU)  interactive users: MUTEX_ALL_ACCESS. The tray app's CreateMutexW on an
#                       existing mutex asks for all access and only then reports "already
#                       exists"; with less it gets access denied, which it does not treat as
#                       "already running". This is the least that works.
#   (A;;GA;;;BA)        administrators: full access, as by default
#   (A;;GA;;;SY)        the system: full access, as by default
#   S:(ML;;NW;;;ME)     medium integrity label, no write-up: a medium-integrity tray app can open
#                       it, low-integrity processes cannot modify it.
_SDDL = "D:(A;;0x1F0001;;;IU)(A;;GA;;;BA)(A;;GA;;;SY)S:(ML;;NW;;;ME)"
_SDDL_REVISION_1 = 1


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wintypes.BOOL),
    ]


# Own library objects, so these argument types never reach other users of ctypes.windll.
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_convert = _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
_convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG))
_convert.restype = wintypes.BOOL
_kernel32.CreateMutexW.argtypes = (ctypes.POINTER(_SecurityAttributes), wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
_kernel32.LocalFree.restype = ctypes.c_void_p
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.restype = wintypes.BOOL


def _create(name):
    """CreateMutexW on `name` with the descriptor `_SDDL`, as (handle, last error).

    The handle is None when the descriptor or the mutex cannot be made; there is no fall-back
    to a default descriptor.
    """
    descriptor = ctypes.c_void_p()
    if not _convert(_SDDL, _SDDL_REVISION_1, ctypes.byref(descriptor), None):
        return None, None
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        handle = _kernel32.CreateMutexW(ctypes.byref(attributes), False, name)
        last_error = ctypes.get_last_error()
    finally:
        _kernel32.LocalFree(descriptor)
    return (handle or None), last_error


def create_mutex(name):
    """Create the named mutex `name` with the descriptor `_SDDL`.

    The descriptor lets a tray app started without elevation find the mutex even when this
    process runs elevated. Returns (MADE, handle), (EXISTS, None) (the handle opened on the
    existing mutex is closed) or (FAILED, None) when the descriptor or the mutex cannot be
    made; there is no fall-back to a default descriptor.
    """
    handle, last_error = _create(name)
    if handle is None:
        return FAILED, None
    if last_error == _ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return EXISTS, None
    return MADE, handle


def hold_mutex(name):
    """Create or open the named mutex `name` (descriptor `_SDDL`) and keep the handle either way.

    For a name that only says "something is running" and refuses nothing: the handle, whether
    the mutex was made or already existed, or None when it could not be made or opened.
    """
    handle, _last_error = _create(name)
    return handle


def close(handle):
    """Close a handle that create_mutex made."""
    _kernel32.CloseHandle(handle)
