"""A guarded, temporary Windows clipboard paste into a WSLg text field."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
from ctypes import wintypes

from dictate.clipboard_keeper import ClipboardKeeper, ClipboardKeeperUnavailable
from dictate.clipboard_windows import WindowsClipboardSession
from dictate.outputs import OutputTargetUnavailable
from dictate.windows_text import _Input, _InputData, _KeyboardInput, _INPUT_KEYBOARD, _KEYEVENTF_KEYUP


class WslClipboardSession(WindowsClipboardSession):
    settle_seconds = .15

    def __init__(self, received):
        super().__init__(require_complete_snapshot=True)
        self._received = received

    def target_has_read(self):
        # The RDP client may read the data to advertise it before the app pastes.
        return self._received()


@dataclass(frozen=True)
class WslPasteResult:
    delivered: bool
    clipboard_error: bool = False


def paste_into_wsl(text, current, check, arm, received):
    """Paste only while both sides can still confirm the original editor."""
    if "\0" in text or not current() or not check():
        return WslPasteResult(False)
    session = None

    def open_session(_plain):
        nonlocal session
        session = WslClipboardSession(received)
        return session

    keeper = ClipboardKeeper(open_session, require_snapshot=True)

    def safe_to_paste():
        return current() and not session.changed_since_write()

    def send():
        if not safe_to_paste() or not arm() or not safe_to_paste():
            raise OutputTargetUnavailable("The original WSL text field is unavailable.")
        _press_paste(safe_to_paste)

    try:
        outcome = keeper.paste(text, send).result()
    except (ClipboardKeeperUnavailable, OSError, OutputTargetUnavailable):
        outcome = keeper.last_outcome
        return WslPasteResult(False, bool(outcome and outcome.saved and not (
            outcome.restored or outcome.kept_newer_copy
        ) and outcome.error))
    return WslPasteResult(
        delivered=outcome.read_signal and not outcome.error,
        clipboard_error=bool(outcome.error and not outcome.restored and not outcome.kept_newer_copy),
    )


def _press_paste(current):
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user.GetAsyncKeyState.restype = ctypes.c_short
    if any(user.GetAsyncKeyState(key) < 0 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C)) or not current():
        raise OutputTargetUnavailable("The WSL paste shortcut could not be sent safely.")
    user.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
    user.SendInput.restype = wintypes.UINT
    ctrl, v = 0xA2, 0x56

    def key(code, release=False):
        flags = _KEYEVENTF_KEYUP if release else 0
        return _Input(_INPUT_KEYBOARD, _InputData(keyboard=_KeyboardInput(code, 0, flags, 0, 0)))

    events = (_Input * 4)(key(ctrl), key(v), key(v, True), key(ctrl, True))
    sent = user.SendInput(len(events), events, ctypes.sizeof(_Input))
    if sent != len(events):
        if sent:
            releases = (_Input * 2)(key(v, True), key(ctrl, True))
            user.SendInput(len(releases), releases, ctypes.sizeof(_Input))
        raise OutputTargetUnavailable("Windows could not send the complete WSL paste shortcut.")
