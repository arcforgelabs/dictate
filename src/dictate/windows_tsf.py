"""Send local dictation drafts to the focused app's Windows text service."""

from __future__ import annotations

import ctypes
import struct
import sys
import time
from ctypes import wintypes
from functools import cache
from pathlib import Path

_PIPE_PREFIX = r"\\.\pipe\ArcForge.Dictate.LiveText."
_UNITS_LIMIT = 4096
_HEADER = struct.Struct("<QII")
_REPLY = struct.Struct("<i")
_ERROR_PIPE_CONNECTED = 535
_ERROR_PIPE_LISTENING = 536
_ERROR_NO_DATA = 232
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_BEGIN, _REVISE, _COMMIT = 1, 2, 3


def activate_text_service() -> bool:
    """Activate the bundled speech profile on this desktop if it was installed."""
    if not getattr(sys, "frozen", False):
        return False
    service = Path(sys.executable).parent / "text-service" / "dictate-tsf.dll"
    if not service.is_file():
        return False
    try:
        library = ctypes.WinDLL(str(service), winmode=0x900)
        activate = library.DictateActivateProfile
        activate.argtypes = ()
        activate.restype = ctypes.HRESULT
        return activate() == 0
    except (OSError, AttributeError):
        return False


@cache
def _api():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel.CreateNamedPipeW.argtypes = (wintypes.LPCWSTR,) + (wintypes.DWORD,) * 6 + (ctypes.c_void_p,)
    kernel.CreateNamedPipeW.restype = wintypes.HANDLE
    kernel.ConnectNamedPipe.argtypes = wintypes.HANDLE, ctypes.c_void_p
    kernel.ConnectNamedPipe.restype = wintypes.BOOL
    kernel.GetNamedPipeClientProcessId.argtypes = wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)
    kernel.GetNamedPipeClientProcessId.restype = wintypes.BOOL
    for method in (kernel.ReadFile, kernel.WriteFile):
        method.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
        method.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel, user


class InlineComposition:
    """One recording's connection to a text service in its original editor."""

    def __init__(self, window: int):
        self._window = window
        self._handle: int | None = None
        self._available = True
        self._published = False

    @property
    def published(self) -> bool:
        # A lost acknowledgement can follow a successful edit. Never type a
        # second copy after putting a composition message on the wire.
        return self._published

    def _connect(self) -> bool:
        kernel, user = _api()
        process = wintypes.DWORD()
        if not user.GetWindowThreadProcessId(self._window, ctypes.byref(process)) or not process.value:
            return False
        duplex_first_instance = 0x00080003
        message_nonblocking_local_only = 0x0F
        handle = kernel.CreateNamedPipeW(
            _PIPE_PREFIX + str(process.value), duplex_first_instance,
            message_nonblocking_local_only, 1, 16384, 16384, 0, None,
        )
        if handle is None or handle == _INVALID_HANDLE:
            return False
        self._handle = handle
        deadline = time.monotonic() + 0.150
        while time.monotonic() < deadline:
            if kernel.ConnectNamedPipe(handle, None) or ctypes.get_last_error() == _ERROR_PIPE_CONNECTED:
                peer = wintypes.ULONG()
                return bool(kernel.GetNamedPipeClientProcessId(handle, ctypes.byref(peer))) and peer.value == process.value
            if ctypes.get_last_error() != _ERROR_PIPE_LISTENING:
                return False
            time.sleep(0.005)
        return False

    def update(self, text: str, *, final: bool = False) -> bool:
        if not self._available or (final and not self._published):
            return False
        data = text.encode("utf-16-le")
        units = len(data) // 2
        if units == 0 or units > _UNITS_LIMIT:
            self.close()
            return False
        if self._handle is None and not self._connect():
            self.close()
            return False
        operation = _COMMIT if final else _REVISE if self._published else _BEGIN
        message = _HEADER.pack(self._window, operation, units) + data
        kernel, _ = _api()
        transferred = wintypes.DWORD()
        if not kernel.WriteFile(self._handle, message, len(message), ctypes.byref(transferred), None):
            self.close()
            return False
        self._published = True
        if transferred.value != len(message):
            self.close()
            return False
        reply = ctypes.create_string_buffer(_REPLY.size)
        deadline = time.monotonic() + 0.200
        while time.monotonic() < deadline:
            if kernel.ReadFile(self._handle, reply, _REPLY.size, ctypes.byref(transferred), None):
                if transferred.value == _REPLY.size and _REPLY.unpack(reply.raw)[0] == 0:
                    return True
                break
            if ctypes.get_last_error() != _ERROR_NO_DATA:
                break
            time.sleep(0.005)
        self.close()
        return False

    def close(self) -> None:
        self._available = False
        if self._handle is not None:
            _api()[0].CloseHandle(self._handle)
            self._handle = None
