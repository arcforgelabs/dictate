"""Launch a Linux desktop app with a private Dictate input method."""

import argparse
from collections import deque
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import socket
from socketserver import StreamRequestHandler, ThreadingUnixStreamServer
import struct
import subprocess
import sys
import tempfile
from threading import Event
import time
from xml.sax.saxutils import escape

SOCKET_NAME = f"dictate-wsl-{os.getpid()}.sock"
MAX_MESSAGE = 65536
ATSPI = "org.a11y.atspi."
REGISTRY = (ATSPI + "Registry", "/org/a11y/atspi/accessible/root")
EDITOR_ROLES = {61, 79}  # Text, Entry. PasswordText has a separate role.
EDITOR_STATES = (1 << 7) | (1 << 8) | (1 << 12)  # Editable, Enabled, Focused


def runtime_dir():
    path = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    directory = path.stat()
    if not path.is_dir() or directory.st_uid != os.getuid() or directory.st_mode & 0o077:
        raise RuntimeError("Dictate needs a private Linux user runtime directory.")
    return path


def private_accessibility_addresses():
    """Find active private accessibility buses advertised by applications we own."""
    runtime = runtime_dir().resolve()
    addresses = set()
    for proc in Path("/proc").iterdir():
        try:
            if not proc.name.isdecimal() or proc.stat().st_uid != os.getuid():
                continue
            environment = (proc / "environ").read_bytes().split(b"\0")
            entry = next((entry for entry in environment if entry.startswith(b"AT_SPI_BUS_ADDRESS=")), b"")
            address = entry.partition(b"=")[2].decode("ascii")
            if address in addresses or not address.startswith("unix:path=") or ";" in address:
                continue
            path = Path(address.removeprefix("unix:path=").split(",", 1)[0]).resolve(strict=True)
            parent = path.parent.stat()
            if (path.is_relative_to(runtime) and path.is_socket() and path.stat().st_uid == os.getuid()
                    and parent.st_uid == os.getuid() and not parent.st_mode & 0o077):
                addresses.add(address)
        except (OSError, UnicodeError, ValueError):
            continue
    return sorted(addresses)


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def start(stack, command, **options):
    process = subprocess.Popen(command, **options)
    stack.callback(stop, process)
    return process


def wait_for_socket(path, process):
    for _ in range(80):
        if path.is_socket():
            return
        if process.poll() is not None:
            break
        time.sleep(.05)
    raise RuntimeError(f"Could not start private {Path(process.args[0]).name}.")


class Accessibility:
    def __init__(self, gio, glib, address):
        self.glib = glib
        self.connection = gio.DBusConnection.new_for_address_sync(
            address, gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None,
        )
        self.focus_generation = 0
        self.focus_changed_at = time.monotonic()
        self.focused_ref = None
        self.connection.signal_subscribe(
            None, ATSPI + "Event.Object", "StateChanged", None, "focused",
            gio.DBusSignalFlags.NONE, self.focus_changed,
        )
        self.call((REGISTRY[0], "/org/a11y/atspi/registry"), ATSPI + "Registry",
                  "RegisterEvent", glib.Variant("(sass)", ("object:state-changed:focused", [], "")))

    def focus_changed(self, _connection, sender, path, _interface, _name, args):
        self.focus_generation += 1
        self.focus_changed_at = time.monotonic()
        if args.get_child_value(1).get_int32():
            self.focused_ref = (sender, path)
        elif self.focused_ref == (sender, path):
            self.focused_ref = None

    def call(self, ref, interface, method, args=None):
        return self.connection.call_sync(*ref, interface, method, args, None, 0, 200, None).unpack()

    def accessible(self, ref, method):
        return self.call(ref, ATSPI + "Accessible", method)[0]

    def prop(self, ref, interface, name):
        return self.call(ref, "org.freedesktop.DBus.Properties", "Get",
                         self.glib.Variant("(ss)", (ATSPI + interface, name)))[0]

    def caret(self, ref):
        states = self.accessible(ref, "GetState")
        if (
            not states or states[0] & EDITOR_STATES != EDITOR_STATES
            or self.accessible(ref, "GetRole") not in EDITOR_ROLES
            or self.call(ref, ATSPI + "Text", "GetNSelections")[0]
        ):
            return None
        caret = self.prop(ref, "Text", "CaretOffset")
        return caret if caret >= 0 else None

    def find_editor(self, title):
        deadline = time.monotonic() + .6
        windows = set()
        for app in self.accessible(REGISTRY, "GetChildren"):
            for candidate in self.accessible(app, "GetChildren"):
                if time.monotonic() > deadline:
                    return None
                if self.prop(candidate, "Accessible", "Name") == title:
                    windows.add(candidate)
        if len(windows) != 1:
            return None
        window = next(iter(windows))
        if self.focused_ref is not None:
            ref = self.focused_ref
            node = ref
            for _ in range(30):
                if time.monotonic() > deadline or not node[0] or node[1].endswith("/null"):
                    break
                if node == window:
                    caret = self.caret(ref)
                    if caret is not None:
                        return node, ref, caret, self.focus_generation
                    break
                node = self.prop(node, "Accessible", "Parent")

        pending = deque([window])
        visited = set()
        found = None
        while pending:
            if time.monotonic() > deadline or len(visited) >= 384:
                return None
            ref = pending.popleft()
            if ref in visited or not ref[0] or ref[1] == "/org/a11y/atspi/null":
                continue
            visited.add(ref)
            caret = self.caret(ref)
            if caret is not None:
                if found is not None:
                    return None
                found = (window, ref, caret, self.focus_generation)
            children = self.accessible(ref, "GetChildren")
            if len(children) + len(pending) > 384:
                return None
            pending.extend(children)
        return found

    def still_editing(self, title, anchor):
        window, ref, caret, generation = anchor
        return (self.focus_generation == generation
                and self.prop(window, "Accessible", "Name") == title
                and self.caret(ref) == caret)


def observe():
    """Check a normally launched app's private bus without changing its environment."""
    from gi.repository import Gio, GLib

    def reply(value):
        print(value, flush=True)

    def message():
        line = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
        if not line or len(line) > MAX_MESSAGE:
            return {}
        result = json.loads(line)
        return result if isinstance(result, dict) else {}

    addresses = private_accessibility_addresses()
    if not addresses or len(addresses) > 8:
        return 1
    reply("ready")
    request = message()
    title, age = request.get("title"), request.get("age")
    if (not isinstance(title, str) or not title or len(title) > 512
            or not isinstance(age, (float, int)) or not 0 <= age < 2):
        return 1

    matches = []
    for address in addresses:
        try:
            bus = Accessibility(Gio, GLib, address)
            editor = bus.find_editor(title)
            if editor is not None:
                matches.append((bus, editor))
        except GLib.Error:
            continue
    if len(matches) != 1:
        return 1
    bus, editor = matches[0]
    _, ref, starting_caret, _ = editor
    loop = GLib.MainLoop()
    expected = ""
    received = ""

    def text_changed(_connection, sender, path, _interface, _signal, args):
        nonlocal received
        if (sender, path) != ref or not expected or bus.focus_generation != editor[3]:
            return
        kind, offset, _length, text, _metadata = args.unpack()
        if kind != "insert" or not isinstance(text, str):
            return
        if offset != starting_caret + len(received):
            return
        received += text.replace("\r\n", "\n")
        if received == expected:
            reply("true")
            loop.quit()
        elif not expected.startswith(received):
            loop.quit()

    bus.connection.signal_subscribe(
        ref[0], ATSPI + "Event.Object", "TextChanged", ref[1], "insert",
        Gio.DBusSignalFlags.NONE, text_changed,
    )
    bus.call((REGISTRY[0], "/org/a11y/atspi/registry"), ATSPI + "Registry", "RegisterEvent",
             GLib.Variant("(sass)", ("object:text-changed:insert", [], ref[0])))

    def on_command(_pipe, _condition):
        nonlocal expected
        try:
            command = message()
            if command and not expected and bus.still_editing(title, editor):
                if command.get("check") is True:
                    reply("true")
                    return True
                text = command.get("arm")
                if isinstance(text, str) and text and "\0" not in text:
                    expected = text.replace("\r\n", "\n")
                    reply("true")
                    return True
        except (GLib.Error, ValueError):
            pass
        loop.quit()
        return False

    GLib.io_add_watch(sys.stdin, GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP, on_command)
    reply("true")
    loop.run()
    return 0


class InputMethod:
    name = "dictate-private"

    def __init__(self, ibus, glib):
        self.ibus = ibus
        ibus.init()
        self.bus = ibus.Bus()
        if not self.bus.is_connected():
            raise RuntimeError("Could not connect to Dictate's private input method.")
        self.engine = None
        self.generation = 0
        self.focus_changed_at = time.monotonic()
        self.ready = False
        method = self

        class Engine(ibus.Engine):
            __gtype_name__ = "DictatePrivateEngine"

            def do_focus_in(self):
                method.generation += 1
                method.focus_changed_at = time.monotonic()
                method.engine = self

            def do_focus_out(self):
                method.generation += 1
                method.focus_changed_at = time.monotonic()
                if method.engine is self:
                    method.engine = None

            def do_focus_in_id(self, path, client):
                self.do_focus_in()

            def do_focus_out_id(self, path):
                self.do_focus_out()

            def do_process_key_event(self, keyval, keycode, state):
                return False

        self.factory = ibus.Factory.new(self.bus.get_connection())
        self.factory.add_engine(self.name, Engine.__gtype__)
        component = ibus.Component.new("org.freedesktop.IBus.DictatePrivate", "Dictate", "1",
                                       "MIT", "Dictate", "", "", "")
        component.add_engine(ibus.EngineDesc.new(self.name, "Dictate", "Dictate WSL input",
                                                 "", "MIT", "Dictate", "", "default"))
        if not self.bus.register_component(component):
            raise RuntimeError("Could not register Dictate's private input method.")
        selected = glib.MainLoop()
        glib.timeout_add(4000, lambda: (selected.quit(), False)[1])

        def finished(bus, result, _data):
            try:
                self.ready = bus.set_global_engine_async_finish(result)
            except glib.Error:
                pass
            finally:
                selected.quit()

        self.bus.set_global_engine_async(self.name, 3500, None, finished, None)
        selected.run()
        if not self.ready:
            raise RuntimeError("Could not select Dictate's private input method.")

    def anchor(self):
        if self.engine is None or not self.bus.is_connected():
            return None
        context = self.bus.current_input_context()
        if not context or "FakeInputContext" in context:
            return None
        return self.engine, self.generation, context

    def commit(self, text):
        self.engine.commit_text(self.ibus.Text.new_from_string(text))


class BridgeServer(ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, accessibility, input_method):
        super().__init__(str(path), BridgeRequest)
        self.accessibility = accessibility
        self.input_method = input_method

    def verify_request(self, request, _address):
        credentials = request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", credentials)
        return uid == os.getuid()

    def on_main_thread(self, operation):
        completed = Event()
        deadline = time.monotonic() + 1.2
        result = None
        glib = self.accessibility.glib

        def invoke():
            nonlocal result
            try:
                if time.monotonic() < deadline:
                    result = operation(deadline)
            except glib.Error:
                pass
            finally:
                completed.set()
            return False

        glib.idle_add(invoke)
        return result if completed.wait(1.2) else None


class BridgeRequest(StreamRequestHandler):
    def read_message(self):
        line = self.rfile.readline(MAX_MESSAGE + 1)
        if not line.endswith(b"\n") or len(line) > MAX_MESSAGE:
            return {}
        value = json.loads(line)
        return value if isinstance(value, dict) else {}

    def reply(self, accepted):
        self.wfile.write(b"true\n" if accepted else b"false\n")

    def handle(self):
        try:
            self.request.settimeout(3)
            request = self.read_message()
            title, age = request.get("title"), request.get("age", 0)
            if (not isinstance(title, str) or not title or len(title) > 512
                    or not isinstance(age, (int, float)) or not 0 <= age <= 2):
                self.reply(False)
                return

            accessibility = self.server.accessibility
            method = self.server.input_method
            # Compare elapsed times, since Windows and WSL can have different wall clocks.
            recording_started = time.monotonic() - age - .03

            def bind(_deadline):
                if max(accessibility.focus_changed_at, method.focus_changed_at) > recording_started:
                    return None
                editor = accessibility.find_editor(title)
                context = method.anchor()
                return (editor, context) if editor is not None and context is not None else None

            anchor = self.server.on_main_thread(bind)
            self.reply(anchor is not None)
            if anchor is None:
                return

            self.request.settimeout(1800)
            text = self.read_message().get("text")
            if not isinstance(text, str) or not text or "\0" in text:
                return
            text.encode("utf-8")  # Reject unpaired surrogates before handing text to GLib.
            editor, context = anchor

            def commit(deadline):
                if (accessibility.still_editing(title, editor) and method.anchor() == context
                        and time.monotonic() < deadline):
                    method.commit(text)
                    return True
                return False

            self.reply(self.server.on_main_thread(commit))
        except (ConnectionError, TimeoutError, ValueError):
            return


def launch(command, on_start):
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import Gio, GLib, IBus

    runtime = runtime_dir()
    bridge = runtime / SOCKET_NAME
    with ExitStack() as stack:
        if bridge.is_socket():
            bridge.unlink()
        work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="dictate-", dir=runtime)))
        session_socket = work / "session"
        config = work / "session.conf"
        config.write_text(
            '<busconfig><type>session</type><listen>unix:path=' + escape(str(session_socket))
            + '</listen><auth>EXTERNAL</auth><policy context="default">'
            '<allow send_destination="*"/><allow receive_sender="*"/><allow own="*"/>'
            '</policy></busconfig>', encoding="utf-8",
        )
        session_address = f"unix:path={session_socket}"
        isolated = {**os.environ, "XDG_RUNTIME_DIR": str(work), "GSETTINGS_BACKEND": "memory",
                    "DBUS_SESSION_BUS_ADDRESS": session_address}
        session = start(stack, ["dbus-daemon", "--nofork", f"--config-file={config}"], env=isolated,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        wait_for_socket(session_socket, session)
        launcher = next((path for path in ("/usr/libexec/at-spi-bus-launcher",
                                           "/usr/lib/at-spi2-core/at-spi-bus-launcher")
                         if Path(path).is_file()), None)
        if launcher is None:
            raise RuntimeError("Install at-spi2-core in the selected WSL distribution.")
        start(stack, [launcher, "--launch-immediately", "--a11y=1"], env=isolated,
              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        session_bus = Gio.DBusConnection.new_for_address_sync(
            session_address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None,
        )
        for _ in range(60):
            try:
                address, = session_bus.call_sync(
                    "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress",
                    None, None, 0, 300, None,
                ).unpack()
                break
            except GLib.Error:
                time.sleep(.05)
        else:
            raise RuntimeError("The private accessibility bus did not start.")
        socket_path = address.removeprefix("unix:path=").split(",", 1)[0]
        if not address.startswith("unix:path=") or not Path(socket_path).resolve().is_relative_to(work):
            raise RuntimeError("The accessibility socket is outside Dictate's private directory.")

        ibus_socket = work / "ibus"
        ibus_address = f"unix:path={ibus_socket}"
        isolated["IBUS_ADDRESS"] = ibus_address
        for variable in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
            directory = work / variable.lower()
            directory.mkdir()
            isolated[variable] = str(directory)
        ibus = start(stack, ["ibus-daemon", "--single", "--panel=disable", "--config=disable",
                             "--emoji-extension=disable", "--cache=none", f"--address={ibus_address}"],
                     env=isolated, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        wait_for_socket(ibus_socket, ibus)
        os.environ["IBUS_ADDRESS"] = ibus_address
        accessibility = Accessibility(Gio, GLib, address)
        method = InputMethod(IBus, GLib)
        server = stack.enter_context(BridgeServer(bridge, accessibility, method))
        stack.callback(bridge.unlink, missing_ok=True)
        bridge.chmod(0o600)

        app_env = {**os.environ, "GTK_IM_MODULE": "ibus", "AT_SPI_BUS_ADDRESS": address,
                   "NO_AT_BRIDGE": "0"}
        app = start(stack, command, env=app_env)
        on_start()
        loop = GLib.MainLoop()
        GLib.io_add_watch(server.socket, GLib.PRIORITY_DEFAULT, GLib.IO_IN,
                          lambda *_: (server.handle_request(), True)[1])

        def check_processes():
            if app.poll() is not None or not method.bus.is_connected():
                loop.quit()
                return False
            return True

        GLib.timeout_add(250, check_processes)
        def quit_loop():
            loop.quit()
            return False

        for sig in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, quit_loop)
        loop.run()
        return app.poll() or 0


def main():
    if sys.argv[1:] == ["observe"]:
        try:
            return observe()
        except (OSError, ImportError, RuntimeError, ValueError):
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fallback", action="store_true", help="launch the app if the bridge is unavailable")
    parser.add_argument("action", choices=["launch"])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("provide a Linux desktop app command after launch --")
    started = False
    original_environment = os.environ.copy()

    def on_start():
        nonlocal started
        started = True

    try:
        return launch(command, on_start)
    except (OSError, ImportError, RuntimeError, ValueError) as error:
        if args.fallback and not started:
            os.execvpe(command[0], command, original_environment)
        parser.exit(1, f"Dictate WSL: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
