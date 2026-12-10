"""Insert literal text into the verified Windows editor without a clipboard transaction."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from struct import iter_unpack
from time import sleep

from dictate.windows_focus import EditorWatch, FocusedEditor, NoWritableFocus, focused_editor


_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_EM_REPLACESEL = 0x00C2
_GWL_STYLE = -16
_ES_READONLY = 0x0800
_ES_PASSWORD = 0x0020
_SMTO_BLOCK = 0x0001
_SMTO_ABORTIFHUNG = 0x0002
_SMTO_ERRORONEXIT = 0x0020
_NATIVE_EDIT_CLASSES = frozenset({"Edit", "RichEdit20W", "RICHEDIT50W", "RichEditD2DPT"})
# Some editors consume rapid VK_PACKET events as repeated characters.
_PACKET_INTERVAL_SECONDS = 0.020
_CHROMIUM_BATCH_SIZE = 64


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


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("active", wintypes.HWND),
        ("focus", wintypes.HWND),
        ("capture", wintypes.HWND),
        ("menu_owner", wintypes.HWND),
        ("move_size", wintypes.HWND),
        ("caret", wintypes.HWND),
        ("caret_rect", wintypes.RECT),
    ]


def _replace_native_selection(text: str, editor: FocusedEditor, user32: ctypes.WinDLL) -> bool:
    """Use the native edit control's undoable selection replacement when available."""
    hwnd = editor.native_window
    if not hwnd or "\0" in text:
        return False

    class_name = ctypes.create_unicode_buffer(64)
    get_class = user32.GetClassNameW
    get_class.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    get_class.restype = ctypes.c_int
    if not get_class(hwnd, class_name, len(class_name)) or class_name.value not in _NATIVE_EDIT_CLASSES:
        return False

    is_unicode = user32.IsWindowUnicode
    is_unicode.argtypes = (wintypes.HWND,)
    is_unicode.restype = wintypes.BOOL
    if not is_unicode(hwnd):
        return False

    get_style = user32.GetWindowLongW
    get_style.argtypes = (wintypes.HWND, ctypes.c_int)
    get_style.restype = wintypes.LONG
    if get_style(hwnd, _GWL_STYLE) & (_ES_READONLY | _ES_PASSWORD):
        raise NoWritableFocus("The original text field is no longer writable.")

    get_gui_info = user32.GetGUIThreadInfo
    get_gui_info.argtypes = (wintypes.DWORD, ctypes.POINTER(_GuiThreadInfo))
    get_gui_info.restype = wintypes.BOOL
    gui = _GuiThreadInfo(size=ctypes.sizeof(_GuiThreadInfo))
    if not editor.still_focused() or not get_gui_info(0, ctypes.byref(gui)) or gui.focus != hwnd:
        raise NoWritableFocus("Focus changed during dictation.")

    send = user32.SendMessageTimeoutW
    send.argtypes = (
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
    )
    send.restype = ctypes.c_ssize_t
    windows_text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    result = ctypes.c_size_t()
    options = _SMTO_BLOCK | _SMTO_ABORTIFHUNG | _SMTO_ERRORONEXIT
    if not send(hwnd, _EM_REPLACESEL, 1, windows_text, options, 300, ctypes.byref(result)):
        # A timed-out edit may still complete. Trying a second mechanism can duplicate it.
        raise NoWritableFocus("Windows could not confirm the text insertion.")
    return True


def send_text(text: str, target: EditorWatch | None = None) -> None:
    if not text:
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    with focused_editor(target) as editor:
        if _replace_native_selection(text, editor, user32):
            return
        send_input = user32.SendInput
        send_input.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
        send_input.restype = wintypes.UINT
        # Chromium handles bursts without coalescing the Unicode key packets.
        batch_size = _CHROMIUM_BATCH_SIZE if editor.framework == "Chrome" else 1
        for index in range(0, len(text), batch_size):
            if index and batch_size == 1:
                sleep(_PACKET_INTERVAL_SECONDS)
            if not editor.still_focused():
                raise NoWritableFocus("Focus changed during dictation.")
            inputs = _unicode_inputs(text[index:index + batch_size])
            sent = send_input(len(inputs), inputs, ctypes.sizeof(_Input))
            if sent != len(inputs):
                raise OSError(f"Windows accepted {sent} of {len(inputs)} text input events")


def _unicode_inputs(text: str) -> ctypes.Array:
    # Each Python slice keeps both UTF-16 units of any supplementary character together.
    code_units = [value for (value,) in iter_unpack("<H", text.encode("utf-16-le"))]
    inputs = (_Input * (len(code_units) * 2))()
    for index, code_unit in enumerate(code_units):
        down, up = inputs[2 * index], inputs[2 * index + 1]
        down.kind = up.kind = _INPUT_KEYBOARD
        down.data.keyboard = _KeyboardInput(scan_code=code_unit, flags=_KEYEVENTF_UNICODE)
        up.data.keyboard = _KeyboardInput(
            scan_code=code_unit, flags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP
        )

    return inputs
