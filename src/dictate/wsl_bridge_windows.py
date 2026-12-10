"""Bind a Windows Dictate recording to an opted-in WSLg text field."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from functools import cache
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from dictate.outputs import OutputTargetUnavailable
from dictate import windows_focus

_DISCOVER_USER = """import os
from pathlib import Path
import pwd
import stat

uids = set()
runtime = Path('/run/user')
directories = list(runtime.iterdir()) if runtime.is_dir() else []
if os.environ.get('XDG_RUNTIME_DIR'):
    directories.append(Path(os.environ['XDG_RUNTIME_DIR']))
for directory in directories:
    try:
        parent = directory.stat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077:
            continue
        for path in directory.glob('dictate-wsl-*.sock'):
            try:
                endpoint = path.lstat()
                if (parent.st_uid == endpoint.st_uid and not endpoint.st_mode & 0o077
                        and stat.S_ISSOCK(endpoint.st_mode)):
                    uids.add(endpoint.st_uid)
            except OSError:
                continue
    except OSError:
        continue
if len(uids) == 1:
    print(pwd.getpwuid(uids.pop()).pw_name)
elif not uids:
    uid = os.getuid()
    if uid:
        print(pwd.getpwuid(uid).pw_name)
    else:
        users = {p.stat().st_uid for p in directories if p.name.isdecimal()
                 and p.name == str(p.stat().st_uid) and p.stat().st_uid != 0}
        if len(users) == 1:
            print(pwd.getpwuid(users.pop()).pw_name)
"""

_WSL_CLIENT = """import os
from contextlib import ExitStack
from pathlib import Path
import socket
import stat
import sys

runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or '/run/user/' + str(os.getuid()))
try:
    directory = runtime.stat()
    if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        sys.exit(1)
    sys.stdout.buffer.write(b'ready\\n')
    sys.stdout.buffer.flush()
    title = sys.stdin.buffer.readline(65537)
    paths = sorted(runtime.glob('dictate-wsl-*.sock'))
    if not title or len(title) > 65536 or len(paths) > 12:
        sys.exit(1)
    with ExitStack() as stack:
        matches = []
        for path in paths:
            try:
                endpoint = path.lstat()
                if (endpoint.st_uid != os.getuid() or endpoint.st_mode & 0o077
                        or not stat.S_ISSOCK(endpoint.st_mode)):
                    continue
                with ExitStack() as connection:
                    bridge = connection.enter_context(socket.socket(socket.AF_UNIX))
                    bridge.settimeout(1.3)
                    bridge.connect(str(path))
                    response = connection.enter_context(bridge.makefile('rb'))
                    bridge.sendall(title)
                    if response.readline(32) == b'true\\n':
                        stack.enter_context(connection.pop_all())
                        matches.append((bridge, response))
            except OSError:
                continue
        if len(matches) != 1:
            sys.exit(1)
        sys.stdout.buffer.write(b'true\\n')
        sys.stdout.buffer.flush()
        message = sys.stdin.buffer.readline(65537)
        if message and len(message) <= 65536:
            bridge, response = matches[0]
            bridge.sendall(message)
            sys.stdout.buffer.write(response.readline(32))
            sys.stdout.buffer.flush()
except OSError:
    pass
"""

_FOREGROUND_EVENT = 3
_QUIT = 0x0012
_QUERY_LIMITED_INFORMATION = 0x1000
_OBSERVER_LOADER = (
    "import sys; size = int(sys.argv[1]); sys.argv[1:] = ['observe']; "
    "exec(compile(sys.stdin.buffer.read(size), '<dictate-wsl>', 'exec'))"
)


def _wsl_command(distribution):
    wsl = Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"
    return [str(wsl), "--distribution", distribution]


def _linux_helper():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "wsl_bridge_linux.py"


def launch_app(argv=None):
    """Entry point for a Windows app shortcut managed by Dictate."""
    parser = argparse.ArgumentParser(prog="dictate-engine wsl-launch", description=launch_app.__doc__)
    parser.add_argument("--distribution", required=True)
    parser.add_argument("--user")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("provide a Linux desktop app command after --")
    if sys.platform != "win32":
        parser.error("this launcher runs on the Windows host")
    if args.distribution.startswith("-") or not _registered_distribution(args.distribution):
        parser.error("specify a registered WSL distribution")
    if args.user and args.user.startswith("-"):
        parser.error("specify a Linux username")

    base = _wsl_command(args.distribution)
    if args.user:
        base.extend(("--user", args.user))
    source = _linux_helper()
    creationflags = subprocess.CREATE_NO_WINDOW
    try:
        mapped = subprocess.run(
            [*base, "--exec", "/usr/bin/wslpath", "-a", "-u", str(source)],
            stdout=subprocess.PIPE, timeout=8, creationflags=creationflags, check=True,
        ).stdout.decode("utf-8").rstrip("\r\n")
        if not mapped.startswith("/"):
            raise ValueError("WSL could not resolve the bundled helper path.")
        return subprocess.call(
            [*base, "--exec", "/usr/bin/python3", "-I", mapped, "--fallback", "launch", "--", *command],
            creationflags=creationflags,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Could not launch the Linux app through Dictate: {error}\n")


@cache
def _window_api():
    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    return user, kernel


def _window_title(window):
    """Return the Windows title of a WSLg window."""
    user, kernel = _window_api()
    buffer = ctypes.create_unicode_buffer(1024)
    if not user.GetClassNameW(window, buffer, len(buffer)) or buffer.value != "RAIL_WINDOW":
        return None
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    process = kernel.OpenProcess(_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    try:
        length = wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(length)):
            return None
        path = Path(buffer.value)
        folder = path.parent.name.lower()
        if path.name.lower() != "msrdc.exe" or not (
            folder == "wsl" or folder.startswith("microsoftcorporationii.windowssubsystemforlinux_")
        ):
            return None
    finally:
        kernel.CloseHandle(process)
    if not user.GetWindowTextW(window, buffer, len(buffer)):
        return None
    return buffer.value


def _registered_distribution(name):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Lxss") as distros:
            for index in range(winreg.QueryInfoKey(distros)[0]):
                with winreg.OpenKey(distros, winreg.EnumKey(distros, index)) as distro:
                    try:
                        if winreg.QueryValueEx(distro, "DistributionName")[0] == name:
                            return True
                    except FileNotFoundError:
                        continue
    except OSError:
        pass
    return False


def recording_for_foreground():
    if sys.platform != "win32":
        return None
    window = windows_focus._foreground_window()
    caption = _window_title(window) if window else None
    if caption is None:
        return None
    title, separator, suffix = caption.rpartition(" (")
    distribution = suffix[:-1] if separator and suffix.endswith(")") else ""
    if not title or not distribution or distribution.startswith("-") or not _registered_distribution(distribution):
        return UnavailableWslRecording()
    return WslRecording(window, caption, title, distribution)


class UnavailableWslRecording:
    def send(self, _text):
        raise OutputTargetUnavailable("Dictate could not confirm the original WSL text field.")

    def close(self):
        pass


class WslRecording(UnavailableWslRecording):
    def __init__(self, window, caption, title, distribution):
        self._started = time.monotonic()
        self.window = window
        self.caption = caption
        self.title = title
        self.distribution = distribution
        self._hook_ready = threading.Event()
        self._bound = threading.Event()
        self._committed = threading.Event()
        self._request = threading.Event()
        self._lost = threading.Event()
        self._stopped = threading.Event()
        self._hook_thread = 0
        self._process_lock = threading.Lock()
        self._process = None
        self._text = ""
        self._accepted = False
        self._clipboard_error = False
        threading.Thread(target=self._watch, name="dictate-wsl-focus", daemon=True).start()
        threading.Thread(target=self._bind, name="dictate-wsl-bridge", daemon=True).start()

    def _watch(self):
        user = ctypes.WinDLL("user32")
        callback_type = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                           wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
        user.SetWinEventHook.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
                                        callback_type, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
        user.SetWinEventHook.restype = wintypes.HANDLE
        user.UnhookWinEvent.argtypes = (wintypes.HANDLE,)
        message = wintypes.MSG()
        user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        user.GetMessageW.restype = ctypes.c_int
        self._hook_thread = threading.get_native_id()

        @callback_type
        def foreground_changed(_hook, _event, window, *_args):
            if window != self.window:
                self._lost.set()
                self._request.set()

        hook = user.SetWinEventHook(_FOREGROUND_EVENT, _FOREGROUND_EVENT, None, foreground_changed,
                                   0, 0, 0)  # WINEVENT_OUTOFCONTEXT
        if not hook or windows_focus._foreground_window() != self.window:
            self._lost.set()
        self._hook_ready.set()
        try:
            if hook and not self._stopped.is_set() and not self._lost.is_set():
                while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                    user.DispatchMessageW(ctypes.byref(message))
        finally:
            if hook:
                user.UnhookWinEvent(hook)
            self._hook_thread = 0
            self._lost.set()

    def _is_current(self):
        return (not self._lost.is_set() and not self._stopped.is_set()
                and windows_focus._foreground_window() == self.window
                and _window_title(self.window) == self.caption)

    def _bind(self):
        if not self._hook_ready.wait(.7) or not self._is_current():
            self._lost.set()
            self._bound.set()
            self._committed.set()
            return
        try:
            base = _wsl_command(self.distribution)
            discovery = subprocess.run(
                [*base, "--exec", "/usr/bin/python3", "-I", "-c", _DISCOVER_USER],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1.5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            user = discovery.stdout.decode("utf-8").strip()
            if (discovery.returncode or not user or not user.isprintable()
                    or user.startswith("-") or any(c.isspace() for c in user)):
                return
            if not self._is_current():
                return
            prefix = [*base, "--user", user, "--exec", "/usr/bin/python3", "-I", "-c"]
            if not self._try_output([*prefix, _WSL_CLIENT]) and self._is_current():
                source = _linux_helper().read_bytes()
                self._try_output([*prefix, _OBSERVER_LOADER, str(len(source))], source)
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            pass
        finally:
            self._bound.set()
            self._committed.set()

    def _try_output(self, command, observer_source=None):
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            with self._process_lock:
                if self._stopped.is_set():
                    process.kill()
                    return False
                self._process = process

            def exchange(request):
                message = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
                if len(message) > 65536:
                    return False
                process.stdin.write(message)
                process.stdin.flush()
                return process.stdout.readline(32) == b"true\n"

            if observer_source is not None:
                process.stdin.write(observer_source)
                process.stdin.flush()
            if (process.stdout.readline(32) != b"ready\n" or not self._is_current()
                    or not exchange({"title": self.title, "age": time.monotonic() - self._started})):
                return False
            self._bound.set()
            if self._request.wait(1800) and self._text and self._is_current():
                if observer_source is None:
                    self._accepted = exchange({"text": self._text})
                else:
                    self._paste(process, exchange)
            # A successful bind selects one route for the entire recording.
            return True
        finally:
            # close() can interrupt a stalled handoff via this process handle.
            process.stdin.close()
            try:
                process.wait(timeout=.25)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            with self._process_lock:
                self._process = None
            process.stdout.close()

    def _paste(self, process, exchange):
        from dictate.windows_wsl_clipboard import paste_into_wsl

        received = threading.Event()

        def read_receipt():
            try:
                if process.stdout.readline(32) == b"true\n":
                    received.set()
            except (OSError, ValueError):
                pass

        def arm():
            if not exchange({"arm": self._text}):
                return False
            threading.Thread(target=read_receipt, name="dictate-wsl-paste-receipt", daemon=True).start()
            return True

        result = paste_into_wsl(
            self._text, self._is_current, lambda: exchange({"check": True}), arm, received.is_set,
        )
        self._accepted = result.delivered
        self._clipboard_error = result.clipboard_error

    def send(self, text):
        if self._bound.wait(1.8) and not self._committed.is_set() and self._is_current():
            self._text = text
            self._request.set()
            if self._committed.wait(5) and self._accepted:
                return
        if self._clipboard_error:
            raise OutputTargetUnavailable("Dictate could not fully restore the Windows clipboard.")
        raise OutputTargetUnavailable("Dictate could not confirm the original WSL text field.")

    def close(self):
        self._stopped.set()
        self._request.set()
        with self._process_lock:
            if self._process is not None and not self._committed.is_set():
                try:
                    self._process.kill()
                except OSError:
                    pass
        thread = self._hook_thread
        if thread:
            ctypes.WinDLL("user32").PostThreadMessageW(thread, _QUIT, 0, 0)


if __name__ == "__main__":
    raise SystemExit(launch_app())
