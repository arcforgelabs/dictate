"""Recognize focused, writable Windows text controls through UI Automation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import ctypes
import threading
from ctypes import wintypes
from dataclasses import dataclass
from functools import cache
from typing import Any


class NoWritableFocus(OSError):
    """Windows could not confirm a focused text control."""


@dataclass(frozen=True, slots=True)
class FocusedEditor:
    native_window: int
    still_focused: Callable[[], bool]
    framework: str = ""


def _is_writable(element: Any, automation: Any) -> bool:
    if (
        not element
        or not element.CurrentHasKeyboardFocus
        or not element.CurrentIsEnabled
        or element.CurrentIsPassword
        or element.CurrentControlType not in (
            automation.UIA_EditControlTypeId, automation.UIA_DocumentControlTypeId,
        )
    ):
        return False
    is_read_only = element.GetCurrentPropertyValueEx(
        automation.UIA_ValueIsReadOnlyPropertyId, True
    )
    if isinstance(is_read_only, bool):
        return not is_read_only
    text_pattern = element.GetCurrentPattern(automation.UIA_TextPatternId)
    if not text_pattern:
        return False
    text_range = text_pattern.QueryInterface(automation.IUIAutomationTextPattern).DocumentRange
    return text_range.GetAttributeValue(automation.UIA_IsReadOnlyAttributeId) is False


def _automation_client(automation: Any, create_object: Callable[..., Any]) -> Any:
    client = create_object(automation.CUIAutomation8, interface=automation.IUIAutomation2)
    client.ConnectionTimeout = 300
    client.TransactionTimeout = 300
    return client


@cache
def _foreground_reader() -> Callable[[], int | None]:
    get_foreground = ctypes.WinDLL("user32").GetForegroundWindow
    get_foreground.argtypes = ()
    get_foreground.restype = wintypes.HWND
    return get_foreground


def _foreground_window() -> int:
    return _foreground_reader()() or 0


class EditorWatch:
    """The writable editor at the start of a dictation, with focus loss latched."""

    def __init__(self) -> None:
        self._lost = threading.Event()
        self._closed = threading.Event()
        self._window = _foreground_window()
        self._identity: tuple[int, ...] | None = None
        if not self._window:
            self._lost.set()
            return
        try:
            # Importing comtypes initializes the importing thread. Do that
            # before starting the dedicated MTA event subscription thread.
            import comtypes  # noqa: F401
        except (ImportError, OSError):
            self._lost.set()
            return
        threading.Thread(target=self._watch, name="dictate-editor-focus", daemon=True).start()

    def _watch(self) -> None:
        import comtypes
        from comtypes.client import CreateObject, GetModule

        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            self._lost.set()
            return
        client = handler = None
        try:
            automation = GetModule("UIAutomationCore.dll")
            client = _automation_client(automation, CreateObject)
            initial = client.GetFocusedElement()
            if not _is_writable(initial, automation) or self._window != _foreground_window():
                return
            identity = tuple(initial.GetRuntimeId())
            if not identity:
                return

            watch = self

            class FocusHandler(comtypes.COMObject):
                _com_interfaces_ = [automation.IUIAutomationFocusChangedEventHandler]

                def HandleFocusChanged(self, sender: Any) -> None:  # noqa: N802
                    try:
                        if not sender or tuple(sender.GetRuntimeId()) != identity:
                            watch._lost.set()
                    except (comtypes.COMError, OSError, TypeError):
                        watch._lost.set()

            handler = FocusHandler().QueryInterface(automation.IUIAutomationFocusChangedEventHandler)
            client.AddFocusChangedEventHandler(None, handler)
            current = client.GetFocusedElement()
            if not current or tuple(current.GetRuntimeId()) != identity or self._window != _foreground_window():
                return
            self._identity = identity
            # Some providers omit a focus event. Also verify focus periodically
            # until delivery, and stop monitoring as soon as the target is lost.
            while not self._lost.is_set():
                if not self.accepts(client.GetFocusedElement()):
                    break
                if self._closed.wait(0.075):
                    break
        except (comtypes.COMError, ImportError, OSError, TypeError):
            return
        finally:
            self._lost.set()
            if client and handler:
                try:
                    client.RemoveFocusChangedEventHandler(handler)
                except (comtypes.COMError, OSError):
                    pass
            del handler, client
            comtypes.CoUninitialize()

    def accepts(self, element: Any) -> bool:
        if self._lost.is_set() or self._identity is None or self._window != _foreground_window():
            return False
        return bool(element and tuple(element.GetRuntimeId()) == self._identity and not self._lost.is_set())

    def current_window(self) -> int:
        if self._lost.is_set() or self._closed.is_set() or self._identity is None:
            return 0
        return self._window if self._window == _foreground_window() else 0

    def close(self) -> None:
        self._closed.set()


@contextmanager
def focused_editor(target: EditorWatch | None = None) -> Iterator[FocusedEditor]:
    """Confirm the editor and return its native handle and focus check."""
    try:
        import comtypes
        from comtypes.client import CreateObject, GetModule
    except (ImportError, OSError) as exc:
        raise NoWritableFocus("Could not check the focused text field.") from exc

    try:
        comtypes.CoInitialize()
    except OSError as exc:
        raise NoWritableFocus("Could not check the focused text field.") from exc
    try:
        try:
            automation = GetModule("UIAutomationCore.dll")
            client = _automation_client(automation, CreateObject)
            initial = client.GetFocusedElement()
            writable = _is_writable(initial, automation)
            if target is not None and not target.accepts(initial):
                raise NoWritableFocus("The original text field lost focus during dictation.")
        except NoWritableFocus:
            raise
        except (comtypes.COMError, ImportError, OSError, TypeError) as exc:
            raise NoWritableFocus("Could not check the focused text field.") from exc
        if not writable:
            raise NoWritableFocus("No writable text field is focused.")
        try:
            native_window = initial.CurrentNativeWindowHandle
            framework = initial.CurrentFrameworkId
        except (comtypes.COMError, OSError):
            native_window, framework = 0, ""

        def still_focused() -> bool:
            try:
                current = client.GetFocusedElement()
                if target is not None:
                    return target.accepts(current)
                return bool(current and client.CompareElements(initial, current))
            except (comtypes.COMError, OSError, TypeError):
                return False

        yield FocusedEditor(native_window, still_focused, framework)
    finally:
        comtypes.CoUninitialize()
