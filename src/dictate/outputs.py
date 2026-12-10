"""Text output adapters and typing backend selection."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from dictate.clipboard_keeper import (
    ClipboardKeeper,
    ClipboardKeeperUnavailable,
    ClipboardSession,
    default_clipboard_keeper,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from dictate.windows_focus import EditorWatch
    from dictate.windows_tsf import InlineComposition
    from dictate.wsl_bridge_windows import UnavailableWslRecording


class OutputError(RuntimeError):
    """Raised when a text output backend fails."""


class OutputTargetUnavailable(OutputError):
    """There is no confirmed writable destination for typed text."""


class BackendUnavailableError(RuntimeError):
    """Raised when no suitable typing backend is available."""


class TextOutput(Protocol):
    name: str

    def send(self, text: str) -> None:
        """Emit text through this output backend."""


def detect_session_type() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session_type in {"x11", "wayland"}:
        return session_type
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def command_exists(command: str) -> bool:
    return shutil.which(command) is not None


@dataclass(slots=True)
class StdoutOutput:
    name: str = "stdout"

    def send(self, text: str) -> None:
        print(text)


@dataclass(slots=True)
class ClipboardOutput:
    name: str = "clipboard"

    def send(self, text: str) -> None:
        if sys.platform.startswith("win"):
            try:
                import pyperclip

                pyperclip.copy(text)
                return
            except ImportError:
                pass
            except Exception as exc:  # noqa: BLE001
                raise OutputError(f"clipboard command failed: {exc}") from exc

        if os.environ.get("WAYLAND_DISPLAY") and command_exists("wl-copy"):
            try:
                subprocess.run(
                    ["wl-copy"],
                    input=text.encode(),
                    check=True,
                )
                return
            except subprocess.CalledProcessError as exc:
                raise OutputError(f"clipboard command failed: {exc}") from exc

        if command_exists("xclip"):
            try:
                _set_x_selection("clipboard", text)
                return
            except subprocess.CalledProcessError as exc:
                raise OutputError(f"clipboard command failed: {exc}") from exc

        try:
            import pyperclip

            pyperclip.copy(text)
        except ImportError as exc:
            raise OutputError("no clipboard backend found; install xclip or pyperclip") from exc
        except Exception as exc:  # noqa: BLE001
            raise OutputError(f"clipboard command failed: {exc}") from exc


@dataclass(slots=True)
class PasteOutput:
    """Insert completed text in one paste instead of simulating every character.

    With a ``keeper`` the clipboard is saved before the paste and put back once
    the target app has read the text, so a dictation leaves it as it was.
    """

    typing_output: TextOutput
    clipboard_output: TextOutput
    keeper: ClipboardKeeper | None = None

    @property
    def name(self) -> str:
        return f"paste/{self.typing_output.name}"

    def send(self, text: str) -> Future | None:
        """Paste ``text``; return once the paste keystroke has been sent.

        With a keeper, returns a future that resolves with the clipboard's
        ``PasteOutcome`` after the restore; otherwise None.
        """
        # Terminals such as the Grok CLI treat Ctrl+V as a media paste. A
        # clipboard that still carries the Dictate window's WebKit target
        # lands as an octet-stream chip instead of the words. Shift+Insert
        # pastes the PRIMARY selection as text.
        plain_text = (
            isinstance(self.typing_output, XdotoolOutput)
            and _focused_window_wants_plain_paste()
        )
        if self.keeper is not None:
            def set_primary(session: ClipboardSession) -> None:
                # Sessions that do not save PRIMARY (Wayland) keep the old
                # behaviour: PRIMARY carries the text and is not restored.
                if plain_text and not session.handles_primary and command_exists("xclip"):
                    _set_x_selection("primary", text)

            try:
                return self.keeper.paste(
                    text,
                    lambda: _send_paste_shortcut(self.typing_output, plain_text=plain_text),
                    plain_text=plain_text,
                    after_write=set_primary,
                )
            except ClipboardKeeperUnavailable as exc:
                logger.warning(
                    "Clipboard could not be saved (%s); pasting without restoring it.", exc
                )

        self.clipboard_output.send(text)
        if plain_text and command_exists("xclip"):
            _set_x_selection("primary", text)
        _send_paste_shortcut(self.typing_output, plain_text=plain_text)
        return None


@dataclass(slots=True)
class XdotoolOutput:
    name: str = "xdotool"

    def send(self, text: str) -> None:
        try:
            subprocess.run(
                ["xdotool", "type", "--clearmodifiers", "--delay", "0", text],
                check=True,
            )
        except FileNotFoundError as exc:
            raise OutputError("xdotool is not installed") from exc
        except subprocess.CalledProcessError as exc:
            raise OutputError(f"xdotool failed: {exc}") from exc


@dataclass(slots=True)
class WtypeOutput:
    name: str = "wtype"

    def send(self, text: str) -> None:
        try:
            subprocess.run(["wtype", "--", text], check=True)
        except FileNotFoundError as exc:
            raise OutputError("wtype is not installed") from exc
        except subprocess.CalledProcessError as exc:
            raise OutputError(f"wtype failed: {exc}") from exc


@dataclass(slots=True)
class YdotoolOutput:
    name: str = "ydotool"

    def send(self, text: str) -> None:
        try:
            subprocess.run(["ydotool", "type", "--key-delay", "0", text], check=True)
        except FileNotFoundError as exc:
            raise OutputError("ydotool is not installed") from exc
        except subprocess.CalledProcessError as exc:
            raise OutputError(f"ydotool failed: {exc}") from exc


@dataclass(slots=True)
class PynputOutput:
    name: str = "pynput"

    def send(self, text: str) -> None:
        try:
            from pynput.keyboard import Controller
        except ImportError as exc:
            raise OutputError("pynput is not installed") from exc
        try:
            Controller().type(text)
        except Exception as exc:  # noqa: BLE001
            raise OutputError(f"pynput failed: {exc}") from exc


@dataclass(slots=True)
class WindowsTextOutput:
    name: str = "windows-text"
    target: EditorWatch | None = None
    composition: InlineComposition | None = None
    inline_enabled: bool = False
    wsl: UnavailableWslRecording | None = None

    def for_recording(self) -> WindowsTextOutput:
        from dictate.windows_focus import EditorWatch
        from dictate.wsl_bridge_windows import recording_for_foreground

        remote = recording_for_foreground()
        if remote is not None:
            return WindowsTextOutput(wsl=remote)
        return WindowsTextOutput(target=EditorWatch(), inline_enabled=self.inline_enabled)

    def close(self) -> None:
        if self.composition is not None:
            self.composition.close()
        if self.target is not None:
            self.target.close()
        if self.wsl is not None:
            self.wsl.close()

    def preview(self, text: str) -> None:
        if not self.inline_enabled:
            return
        from dictate.windows_tsf import InlineComposition

        window = self.target.current_window() if self.target is not None else 0
        if not window:
            if self.composition is not None:
                self.composition.close()
            return
        if self.composition is None:
            self.composition = InlineComposition(window)
        try:
            self.composition.update(text)
        except (OSError, UnicodeError):
            self.composition.close()

    def send(self, text: str) -> None:
        if self.wsl is not None:
            self.wsl.send(text)
            return
        from dictate.windows_focus import NoWritableFocus
        from dictate.windows_text import send_text

        try:
            if self.composition is not None and self.composition.published:
                if self.target is None or not self.target.current_window() or not self.composition.update(text, final=True):
                    raise OutputTargetUnavailable("The inline draft is no longer editable.")
                return
            if self.target is None:
                send_text(text)
            else:
                send_text(text, self.target)
        except NoWritableFocus as exc:
            raise OutputTargetUnavailable(str(exc)) from exc
        except (OSError, UnicodeError) as exc:
            raise OutputError(f"Windows text input failed: {exc}") from exc


def python_module_available(module_name: str) -> bool:
    try:
        __import__(module_name)
    except ImportError:
        return False
    return True


def clipboard_backend_available() -> bool:
    if (os.environ.get("WAYLAND_DISPLAY") and command_exists("wl-copy")) or command_exists("xclip"):
        return True
    return python_module_available("pyperclip")


def available_typing_backends() -> list[str]:
    backends: list[str] = []
    for backend in ("xdotool", "wtype", "ydotool", "pynput"):
        if backend == "pynput":
            if python_module_available("pynput"):
                backends.append(backend)
        elif command_exists(backend):
            backends.append(backend)
    return backends


def _build_typing_output(backend: str) -> TextOutput:
    if backend == "xdotool":
        return XdotoolOutput()
    if backend == "wtype":
        return WtypeOutput()
    if backend == "ydotool":
        return YdotoolOutput()
    if backend == "pynput":
        return PynputOutput()
    raise BackendUnavailableError(f"unknown typing backend: {backend}")


def _paste_output(typing_output: TextOutput) -> PasteOutput:
    return PasteOutput(typing_output, ClipboardOutput(), default_clipboard_keeper())


def resolve_typing_backend(preferred: str = "auto") -> TextOutput:
    """Pick a backend that inserts completed dictations into the focused control."""
    session = detect_session_type()
    if session == "windows":
        if preferred in {"auto", "pynput"}:
            from dictate.windows_tsf import activate_text_service

            return WindowsTextOutput(inline_enabled=activate_text_service())
        raise BackendUnavailableError(f"typing backend '{preferred}' is unavailable on Windows")
    if preferred != "auto":
        if preferred == "pynput":
            if not python_module_available("pynput"):
                raise BackendUnavailableError("requested typing backend 'pynput' is not installed")
            return _paste_output(PynputOutput())
        if not command_exists(preferred):
            raise BackendUnavailableError(
                f"requested typing backend '{preferred}' is not installed"
            )
        return _paste_output(_build_typing_output(preferred))

    if session == "wayland":
        candidates = ["wtype", "ydotool", "xdotool"]
    elif session == "x11":
        candidates = ["xdotool", "wtype", "ydotool"]
    else:
        candidates = ["xdotool", "wtype", "ydotool", "pynput"]

    for candidate in candidates:
        if candidate == "pynput":
            if python_module_available("pynput"):
                return _paste_output(PynputOutput())
        elif command_exists(candidate):
            return _paste_output(_build_typing_output(candidate))

    raise BackendUnavailableError(
        "no typing backend found; install one of: xdotool, wtype, ydotool, pynput"
    )


# Process name or window-class fragments. Any of these means the focused
# window is a terminal, so paste must be plain text rather than Ctrl+V.
# "terminal" covers gnome-terminal, xfce4-terminal, and the rest of that family.
_PLAIN_PASTE_WINDOW_MARKERS = (
    "ghostty",
    "kitty",
    "alacritty",
    "wezterm",
    "terminal",
    "console",
    "kgx",
    "ptyxis",
    "tilix",
    "xterm",
    "konsole",
    "warp",
    "foot",
    "rio",
    "contour",
    "tabby",
    "hyper",
)


def _set_x_selection(selection: str, text: str) -> None:
    subprocess.run(
        ["xclip", "-selection", selection, "-t", "UTF8_STRING"],
        input=text.encode(),
        check=True,
    )


def _focused_window_label() -> str:
    """Class, process name, and title of the focused window.

    ``xdotool`` here has ``getwindowname`` and does not have
    ``getwindowclassname``. The process name and ``WM_CLASS`` are what decide
    that a window is a terminal. Ghostty reports ``com.mitchellh.ghostty``.
    """
    if not command_exists("xdotool"):
        return ""
    parts: list[str] = []
    try:
        wid = subprocess.run(
            ["xdotool", "getactivewindow"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return ""
    window_id = wid.stdout.strip()
    if not window_id:
        return ""
    if command_exists("xprop"):
        try:
            props = subprocess.run(
                ["xprop", "-id", window_id, "WM_CLASS", "WM_NAME"],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            props = None
        if props is not None:
            parts.append(props.stdout)
    for args in (
        ["xdotool", "getwindowname", window_id],
        ["xdotool", "getwindowpid", window_id],
    ):
        try:
            completed = subprocess.run(
                args,
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            continue
        parts.append(completed.stdout)
        if args[1] == "getwindowpid":
            pid = completed.stdout.strip()
            if pid.isdigit():
                try:
                    parts.append(Path(f"/proc/{pid}/comm").read_text(encoding="utf-8"))
                except OSError:
                    pass
    return " ".join(parts).lower()


def _focused_window_wants_plain_paste() -> bool:
    label = _focused_window_label()
    return any(marker in label for marker in _PLAIN_PASTE_WINDOW_MARKERS)


def _send_paste_shortcut(output: TextOutput, *, plain_text: bool = False) -> None:
    try:
        if isinstance(output, XdotoolOutput):
            key = "shift+Insert" if plain_text else "ctrl+v"
            subprocess.run(["xdotool", "key", "--clearmodifiers", key], check=True)
            return
        if isinstance(output, WtypeOutput):
            subprocess.run(
                ["wtype", "-M", "ctrl", "-P", "v", "-p", "v", "-m", "ctrl"],
                check=True,
            )
            return
        if isinstance(output, YdotoolOutput):
            subprocess.run(
                ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"],
                check=True,
            )
            return
        if isinstance(output, PynputOutput):
            from pynput.keyboard import Controller, Key

            keyboard = Controller()
            with keyboard.pressed(Key.ctrl):
                keyboard.press("v")
                keyboard.release("v")
            return
    except FileNotFoundError as exc:
        raise OutputError(f"{output.name} is not installed") from exc
    except subprocess.CalledProcessError as exc:
        raise OutputError(f"{output.name} paste failed: {exc}") from exc
    except ImportError as exc:
        raise OutputError("pynput is not installed") from exc
    except Exception as exc:  # noqa: BLE001
        raise OutputError(f"{output.name} paste failed: {exc}") from exc
    raise OutputError(f"typing backend cannot paste: {output.name}")
