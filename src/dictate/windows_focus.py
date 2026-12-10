"""Recognize focused, writable Windows text controls through UI Automation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any


class NoWritableFocus(OSError):
    """Windows could not confirm a focused text control."""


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


@contextmanager
def focused_editor() -> Iterator[Callable[[], bool]]:
    """Confirm the initial editor and return a check for focus changes."""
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
            client = CreateObject(automation.CUIAutomation8, interface=automation.IUIAutomation2)
            client.ConnectionTimeout = 300
            client.TransactionTimeout = 300
            initial = client.GetFocusedElement()
            writable = _is_writable(initial, automation)
        except (comtypes.COMError, ImportError, OSError) as exc:
            raise NoWritableFocus("Could not check the focused text field.") from exc
        if not writable:
            raise NoWritableFocus("No writable text field is focused.")

        def still_focused() -> bool:
            try:
                current = client.GetFocusedElement()
                return bool(current and client.CompareElements(initial, current))
            except (comtypes.COMError, OSError):
                return False

        yield still_focused
    finally:
        comtypes.CoUninitialize()
