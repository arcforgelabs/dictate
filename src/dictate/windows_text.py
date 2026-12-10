"""Send literal UTF-16 text to the focused Windows control."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from struct import iter_unpack
from time import sleep

from dictate.windows_focus import EditorWatch, NoWritableFocus, focused_editor


_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
# Some editors consume rapid VK_PACKET events as repeated characters.
_PACKET_INTERVAL_SECONDS = 0.020


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouse_data", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra_info", ctypes.c_size_t),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("virtual_key", wintypes.WORD),
        ("scan_code", wintypes.WORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("extra_info", ctypes.c_size_t),
    ]


class _InputData(ctypes.Union):
    # The mouse member determines the size of the native INPUT union.
    _fields_ = [("mouse", _MouseInput), ("keyboard", _KeyboardInput)]


class _Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("data", _InputData)]


def send_text(text: str, target: EditorWatch | None = None) -> None:
    if not text:
        return
    send_input = ctypes.WinDLL("user32", use_last_error=True).SendInput
    send_input.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
    send_input.restype = wintypes.UINT

    with focused_editor(target) as still_focused:
        for index, character in enumerate(text):
            if index:
                sleep(_PACKET_INTERVAL_SECONDS)
            if not still_focused():
                raise NoWritableFocus("Focus changed during dictation.")
            inputs = _unicode_inputs(character)
            sent = send_input(len(inputs), inputs, ctypes.sizeof(_Input))
            if sent != len(inputs):
                raise OSError(f"Windows accepted {sent} of {len(inputs)} text input events")


def _unicode_inputs(character: str) -> ctypes.Array:
    # Keep both UTF-16 units of a supplementary character in the same call.
    code_units = [value for (value,) in iter_unpack("<H", character.encode("utf-16-le"))]
    inputs = (_Input * (len(code_units) * 2))()
    for index, code_unit in enumerate(code_units):
        down, up = inputs[2 * index], inputs[2 * index + 1]
        down.kind = up.kind = _INPUT_KEYBOARD
        down.data.keyboard = _KeyboardInput(scan_code=code_unit, flags=_KEYEVENTF_UNICODE)
        up.data.keyboard = _KeyboardInput(
            scan_code=code_unit, flags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP
        )

    return inputs
