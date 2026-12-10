from __future__ import annotations

import ast
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from dictate import platform_paths
from dictate.config import Config
from dictate.doctor import (
    _desktop_entry_path,
    _fix_items,
    _install_linux_desktop_entry,
    _update_paths,
    build_parser,
    run_doctor,
)
from dictate.outputs import (
    OutputError, OutputTargetUnavailable, WindowsTextOutput, detect_session_type, resolve_typing_backend,
)
from dictate.windows_focus import FocusedEditor, NoWritableFocus, _is_writable
from dictate.preflight import PreflightReport, _check_microphone
from dictate.startup import set_startup_enabled, startup_enabled, startup_entry_path
from dictate.windows_tray import (
    NIF_ICON,
    NIF_TIP,
    NIM_MODIFY,
    WM_RECORDING_CHANGED,
    WindowsTrayIcon,
    _NOTIFYICONDATAW,
)
from dictate.version import RELEASE_VERSION


class WindowsPlatformTests(unittest.TestCase):
    def test_windows_microphone_preflight_skips_linux_audio_advice(self) -> None:
        microphone = {"name": "Microphone", "max_input_channels": 1}
        sounddevice = MagicMock()
        sounddevice.query_devices.side_effect = lambda *args: microphone if args else [microphone]
        sounddevice.default.device = (0, -1)
        report = PreflightReport()

        with (
            patch.object(sys, "platform", "win32"),
            patch.dict(sys.modules, {"sounddevice": sounddevice}),
            patch("dictate.audio.resolve_input_capture", return_value=(0, 16000)),
        ):
            _check_microphone(report)

        self.assertEqual(report.warnings, [])
        self.assertIn("Microphone capture device: Microphone", report.notes)
        sounddevice.query_hostapis.assert_not_called()

    def test_windows_config_dir_uses_appdata(self) -> None:
        with patch("dictate.platform_paths.sys.platform", "win32"):
            with patch.dict("os.environ", {"APPDATA": r"C:\Users\sam\AppData\Roaming"}):
                self.assertEqual(
                    platform_paths.user_config_dir(),
                    Path(r"C:\Users\sam\AppData\Roaming") / "dictate",
                )

    def test_windows_session_type(self) -> None:
        with patch("dictate.outputs.sys.platform", "win32"):
            self.assertEqual(detect_session_type(), "windows")

    def test_windows_dictation_inserts_without_using_the_clipboard(self) -> None:
        for backend in ("auto", "pynput"):
            with (
                self.subTest(backend=backend),
                patch("dictate.outputs.detect_session_type", return_value="windows"),
                patch("dictate.outputs.default_clipboard_keeper") as clipboard,
                patch("dictate.windows_text.send_text") as send,
            ):
                output = resolve_typing_backend(backend)
                self.assertIsInstance(output, WindowsTextOutput)
                output.send("Dictation stays off the clipboard.")
                send.assert_called_once_with("Dictation stays off the clipboard.")
                clipboard.assert_not_called()

    def test_wsl_window_routes_to_the_bridge_without_native_input_fallback(self) -> None:
        from dictate.wsl_bridge_windows import UnavailableWslRecording

        with (
            patch("dictate.wsl_bridge_windows.sys.platform", "win32"),
            patch("dictate.windows_focus._foreground_window", return_value=19),
            patch("dictate.wsl_bridge_windows._window_title", return_value="Editor (Ubuntu)"),
            patch("dictate.wsl_bridge_windows._registered_distribution", return_value=True),
            patch("dictate.wsl_bridge_windows.WslRecording", return_value=UnavailableWslRecording()) as bind,
            patch("dictate.windows_text.send_text") as send,
            patch("dictate.outputs.default_clipboard_keeper") as clipboard,
        ):
            recording = WindowsTextOutput(inline_enabled=True).for_recording()
            bind.assert_called_once_with(19, "Editor (Ubuntu)", "Editor", "Ubuntu")
            recording.preview("private draft")
            with self.assertRaises(OutputTargetUnavailable):
                recording.send("Final words")
            recording.close()
            send.assert_not_called()
            clipboard.assert_not_called()

    def test_windows_text_uses_literal_utf16_input(self) -> None:
        with (
            patch("ctypes.WinDLL", create=True) as win_dll,
            patch("dictate.windows_text.sleep") as pause,
            patch("dictate.windows_text.focused_editor") as guard,
        ):
            guard.return_value.__enter__.return_value = FocusedEditor(0, lambda: True)
            driver = win_dll.return_value.SendInput
            driver.side_effect = lambda count, events, size: count
            WindowsTextOutput().send("A\n\U0001f680")

        self.assertEqual([call.args[0] for call in driver.call_args_list], [2, 2, 4])
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(
            [
                (event.kind, event.data.keyboard.virtual_key, event.data.keyboard.scan_code, event.data.keyboard.flags)
                for call in driver.call_args_list
                for event in call.args[1]
            ],
            [
                (1, 0, unit, flags)
                for unit in (ord("A"), 10, 0xD83D, 0xDE80)
                for flags in (4, 6)
            ],
        )

    def test_windows_text_reports_rejected_input(self) -> None:
        with (
            patch("ctypes.WinDLL", create=True) as win_dll,
            patch("dictate.windows_text.focused_editor") as guard,
        ):
            guard.return_value.__enter__.return_value = FocusedEditor(0, lambda: True)
            win_dll.return_value.SendInput.return_value = 0
            with self.assertRaisesRegex(OutputError, "accepted 0 of 2"):
                WindowsTextOutput().send("a")

    def test_windows_native_editor_uses_one_undoable_edit(self) -> None:
        for dispatched in (True, False):
            with (
                self.subTest(dispatched=dispatched),
                patch("ctypes.WinDLL", create=True) as win_dll,
                patch("dictate.windows_text.focused_editor") as guard,
            ):
                def get_class(hwnd, name, size):
                    name.value = "RichEditD2DPT"
                    return len(name.value)

                def get_focus(thread, info):
                    info._obj.focus = 123
                    return True

                guard.return_value.__enter__.return_value = FocusedEditor(123, lambda: True)
                api = win_dll.return_value
                api.GetClassNameW.side_effect = get_class
                api.IsWindowUnicode.return_value = True
                api.GetWindowLongW.return_value = 0
                api.GetGUIThreadInfo.side_effect = get_focus
                api.SendMessageTimeoutW.return_value = dispatched
                if dispatched:
                    WindowsTextOutput().send("Fast text\n🚀")
                else:
                    with self.assertRaisesRegex(OutputTargetUnavailable, "could not confirm"):
                        WindowsTextOutput().send("Fast text\n🚀")
                api.SendMessageTimeoutW.assert_called_once()
                self.assertEqual(api.SendMessageTimeoutW.call_args.args[:4], (123, 0x00C2, 1, "Fast text\r\n🚀"))
                api.SendInput.assert_not_called()

    def test_windows_text_never_injects_into_an_unconfirmed_target(self) -> None:
        with (
            patch("ctypes.WinDLL", create=True) as win_dll,
            patch("dictate.windows_text.focused_editor", side_effect=NoWritableFocus("No editor")),
        ):
            with self.assertRaisesRegex(OutputTargetUnavailable, "No editor"):
                WindowsTextOutput().send("a")
        win_dll.return_value.SendInput.assert_not_called()

    def test_windows_text_stops_injecting_when_focus_changes(self) -> None:
        for framework, expected_events in (("", 2), ("Chrome", 128)):
            with self.subTest(framework=framework):
                self._check_windows_text_stops_injecting(framework, expected_events)

    def _check_windows_text_stops_injecting(self, framework: str, expected_events: int) -> None:
        with (
            patch("ctypes.WinDLL", create=True) as win_dll,
            patch("dictate.windows_text.focused_editor") as guard,
        ):
            checks = iter((True, False))
            guard.return_value.__enter__.return_value = FocusedEditor(0, lambda: next(checks), framework)
            driver = win_dll.return_value.SendInput
            driver.side_effect = lambda count, events, size: count
            with self.assertRaisesRegex(OutputTargetUnavailable, "Focus changed"):
                WindowsTextOutput().send("a" * 80)
            driver.assert_called_once()
            self.assertEqual(driver.call_args.args[0], expected_events)
            self.assertEqual(driver.call_args.args[1][0].data.keyboard.scan_code, ord("a"))

    def test_windows_guard_requires_a_writable_focused_standard_text_control(self) -> None:
        automation = types.SimpleNamespace(
            UIA_EditControlTypeId=50004, UIA_DocumentControlTypeId=50030, UIA_ValueIsReadOnlyPropertyId=30046,
        )
        field = MagicMock(
            CurrentHasKeyboardFocus=True, CurrentIsEnabled=True, CurrentIsPassword=False, CurrentControlType=50004,
        )
        field.GetCurrentPropertyValueEx.return_value = False
        self.assertTrue(_is_writable(field, automation))
        for attribute, value in (
            ("CurrentHasKeyboardFocus", False), ("CurrentIsEnabled", False),
            ("CurrentIsPassword", True), ("CurrentControlType", 50000),
        ):
            with self.subTest(attribute=attribute), patch.object(field, attribute, value):
                self.assertFalse(_is_writable(field, automation))
        field.GetCurrentPropertyValueEx.return_value = True
        self.assertFalse(_is_writable(field, automation))
    def test_windows_doctor_checks_start_menu_shortcut_path(self) -> None:
        with patch("dictate.startup.sys.platform", "win32"):
            with patch.dict("os.environ", {"APPDATA": r"C:\Users\sam\AppData\Roaming"}):
                self.assertEqual(
                    _desktop_entry_path(),
                    Path(r"C:\Users\sam\AppData\Roaming")
                    / "Microsoft"
                    / "Windows"
                    / "Start Menu"
                    / "Programs"
                    / "Dictate.lnk",
                )

    def test_doctor_parser_accepts_fix_and_update_paths(self) -> None:
        args = build_parser().parse_args(["--quick", "--fix", "--update-paths"])

        self.assertTrue(args.quick)
        self.assertTrue(args.fix)
        self.assertTrue(args.update_paths)

    def test_windows_doctor_does_not_require_clipboard_for_dictation(self) -> None:
        report = types.SimpleNamespace(ok=True, notes=[], warnings=[], errors=[])
        config = types.SimpleNamespace()
        with (
            patch("dictate.doctor.sys.platform", "win32"),
            patch("dictate.doctor.load_config", return_value=config),
            patch("dictate.doctor.run_preflight", return_value=report) as preflight,
            patch("dictate.doctor._check_runtime_paths"),
            patch("dictate.doctor._print_report"),
        ):
            result = run_doctor(["--quick"])

        self.assertEqual(result, 0)
        self.assertFalse(preflight.call_args.kwargs["require_clipboard"])

    def test_windows_doctor_update_paths_label_hosted_installer_as_developer_bootstrap(self) -> None:
        with patch("dictate.doctor.sys.platform", "win32"):
            updates = _update_paths()

        self.assertTrue(
            any(
                "Developer bootstrap install/update" in item
                and "cdn.jsdelivr.net/npm/@arcforgelabs/dictate" in item
                for item in updates
            )
        )
        self.assertTrue(any("install-windows.ps1" in item for item in updates))
        self.assertTrue(any("install-windows-wizard.ps1" in item for item in updates))
        self.assertTrue(any("update-windows.ps1" in item for item in updates))
        self.assertTrue(any("uninstall-windows.ps1" in item for item in updates))

    def test_doctor_fix_items_include_launcher_repair(self) -> None:
        report = types.SimpleNamespace(
            warnings=[
                "Desktop entry not found: C:\\Users\\sam\\Dictate.lnk",
                "Startup entry not found: C:\\Users\\sam\\Startup\\Dictate.lnk",
            ],
            errors=[],
        )

        self.assertIn(
            "Run `dictate doctor --fix` to recreate Start Menu/Desktop launchers.",
            _fix_items(report),
        )
        self.assertIn(
            "Run `dictate doctor --fix` to restore launch-on-startup integration.",
            _fix_items(report),
        )

    def test_doctor_fix_can_recreate_linux_desktop_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "share"
            config_dir = Path(temp_dir) / "config"
            with (
                patch("dictate.startup.sys.platform", "linux"),
                patch.dict(
                    "os.environ",
                    {
                        "XDG_DATA_HOME": str(data_dir),
                        "XDG_CONFIG_HOME": str(config_dir),
                        "XDG_DATA_DIRS": str(Path(temp_dir) / "system"),
                    },
                ),
                patch("dictate.startup.shutil.which", return_value="/usr/bin/dictate"),
                patch("dictate.startup.subprocess.run") as run,
            ):
                _install_linux_desktop_entry()
                desktop_path = data_dir / "applications" / "dictate.desktop"
                settings_path = data_dir / "applications" / "dictate-settings.desktop"
                startup_path = config_dir / "autostart" / "dictate.desktop"
                content = desktop_path.read_text(encoding="utf-8")
                startup_content = startup_path.read_text(encoding="utf-8")

        self.assertIn("Exec=/usr/bin/dictate", content)
        self.assertIn("Icon=", content)
        self.assertIn("Terminal=false", content)
        self.assertFalse(settings_path.exists())
        self.assertIn("X-GNOME-Autostart-enabled=true", startup_content)
        run.assert_called_once()

    def test_linux_startup_toggle_writes_and_removes_autostart_entry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_dir = Path(temp_dir) / "config"
            with (
                patch("dictate.startup.sys.platform", "linux"),
                patch.dict("os.environ", {"XDG_CONFIG_HOME": str(config_dir)}),
                patch("dictate.startup.shutil.which", return_value="/usr/bin/dictate"),
            ):
                self.assertFalse(startup_enabled())
                set_startup_enabled(True)
                path = startup_entry_path()
                content = path.read_text(encoding="utf-8")

                self.assertTrue(startup_enabled())
                self.assertIn("Exec=/usr/bin/dictate", content)
                self.assertIn("X-GNOME-Autostart-enabled=true", content)

                set_startup_enabled(False)

                self.assertFalse(startup_enabled())
                self.assertFalse(path.exists())

    def test_windows_control_defaults_match_repo_stt_default(self) -> None:
        source_path = Path(__file__).resolve().parents[1] / "src" / "dictate" / "windows_control.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        assignments = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"DEFAULT_BACKEND", "DEFAULT_MODELS"}
        }

        self.assertEqual(assignments["DEFAULT_BACKEND"], "parakeet")
        self.assertEqual(assignments["DEFAULT_MODELS"]["parakeet"], "parakeet-tdt-0.6b-v2")
        self.assertEqual(set(assignments["DEFAULT_MODELS"]), {"parakeet"})

    def test_windows_tray_controls_open_full_dictate_app_before_legacy_panel(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "src" / "dictate" / "windows_tray.py").read_text(
            encoding="utf-8"
        )

        self.assertIn('IDM_OPEN_DICTATE = 1002', source)
        self.assertIn('"Open Dictate"', source)
        self.assertIn('ui_launcher.open_settings_window', source)
        self.assertIn('ui_launcher.ensure_server_started(daemon)', source)
        self.assertIn('[sys.executable, "-m", "dictate", "controls"]', source)

    def test_windows_installer_shortcut_starts_tray_launcher(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("[switch]$NoStartup", script)
        self.assertIn('$installExtras = @("windows")', script)
        # -Meeting is retired (#140): accepted, ignored, never installs the extra.
        self.assertIn("[switch]$Meeting", script)
        self.assertIn("Ignoring -Meeting", script)
        self.assertNotIn('$installExtras += "meeting"', script)
        self.assertIn('$installTarget = "${PSScriptRoot}[$($installExtras -join', script)
        self.assertIn('Join-Path $ScriptsDir "dictate-tray.cmd"', script)
        self.assertIn('Join-Path $ScriptsDir "dictate-tray.vbs"', script)
        self.assertIn('"%SCRIPT_DIR%dictate.exe" --type-backend pynput %*', script)
        self.assertIn('$wscript = Join-Path $env:WINDIR "System32\\wscript.exe"', script)
        self.assertIn('Install-StartMenuShortcut -TargetPath $wscript -Arguments $trayArgs', script)
        self.assertIn('Install-StartupShortcut -TargetPath $wscript -Arguments $trayArgs', script)
        self.assertIn('Join-Path $programsDir "Dictate Controls.lnk"', script)

    def test_desktop_bundles_stage_parakeet_and_no_meeting_runtime(self) -> None:
        # Meeting capture was removed (#140): no build installs the meeting
        # extra, stages a pyannote model or needs a Hugging Face token, and the
        # engine spec fails the freeze if torch or pyannote comes back.
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts" / "build-windows-desktop.ps1").read_text(encoding="utf-8")
        linux_script = (root / "scripts" / "build-linux-desktop.sh").read_text(encoding="utf-8")
        engine_script = (root / "packaging" / "build-engine.sh").read_text(encoding="utf-8")
        spec = (root / "packaging" / "dictate-engine.spec").read_text(encoding="utf-8")
        shell = (root / "ui-shell" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")

        self.assertIn("$Root[windows]", script)
        self.assertIn("prepare-parakeet-v2-int8-model.py", script)
        self.assertIn("parakeet-tdt-0.6b-v2-onnx", script)
        self.assertIn("[x11,wayland]", engine_script)
        self.assertIn("prepare-parakeet-v2-int8-model.py", engine_script)
        self.assertNotIn("[x11,wayland,meeting]", engine_script)
        self.assertNotIn("prepare-pyannote", engine_script)
        self.assertNotIn("HF_TOKEN", engine_script)
        for text in (script, linux_script, shell):
            self.assertNotIn("meeting", text.lower())
            self.assertNotIn("pyannote", text.lower())
            self.assertNotIn("HF_TOKEN", text)
        self.assertIn('grep -q appimage', linux_script)
        self.assertIn("unset DICTATE_ONEFILE", linux_script)
        self.assertIn("cp -a packaging/dist/dictate-engine/. ui-shell/src-tauri/engine/", linux_script)
        self.assertNotIn('"pyannote.audio"', spec)
        removed = spec[spec.index("_REMOVED_PACKAGES = {"):spec.index("_REMOVED_DIRS")]
        for package in ("torch", "torchaudio", "torchcodec", "pyannote"):
            self.assertIn(f'"{package}"', removed)
        self.assertIn(r"-o -name 'libtorch*' -o \( -type d -name 'pyannote*' \)", engine_script)
        self.assertIn("DICTATE_PARAKEET_MODEL_PATH", shell)
        self.assertIn("bundled_parakeet_model", shell)

    def test_windows_desktop_bundle_installs_the_onedir_engine(self) -> None:
        root = Path(__file__).resolve().parents[1]
        script = (root / "scripts" / "build-windows-desktop.ps1").read_text(encoding="utf-8")
        spec = (root / "packaging" / "dictate-engine.spec").read_text(encoding="utf-8")
        tauri = json.loads(
            (root / "ui-shell" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )
        # A onefile engine unpacks itself on every launch (#131).
        self.assertNotIn('$env:DICTATE_ONEFILE = "1"', script)
        self.assertIn("Remove-Item Env:DICTATE_ONEFILE", script)
        self.assertIn('"packaging\\dist\\dictate-engine"', script)
        self.assertIn('Copy-Item (Join-Path $EngineDist "*") $StageDir -Recurse -Force', script)
        self.assertIn('"_internal"', script)
        self.assertIn("$MaxEnginePathLength = 150", script)
        self.assertIn("engine/**/*", tauri["bundle"]["resources"])
        self.assertIn('if os.name == "nt":', spec)
        self.assertIn('".lib"', spec)
    def test_windows_engine_smoke_starts_the_engine_like_the_shell(self) -> None:
        root = Path(__file__).resolve().parents[1]
        smoke = (root / "scripts" / "windows-engine-smoke.ps1").read_text(encoding="utf-8")
        shell = (root / "ui-shell" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")

        self.assertIn('cmd.arg("--no-tray").env("DICTATE_UI_SERVER", "1");', shell)
        self.assertIn('$psi.Arguments = "--no-tray"', smoke)
        self.assertIn('$psi.EnvironmentVariables["DICTATE_UI_SERVER"] = "1"', smoke)
        self.assertIn('$psi.EnvironmentVariables["LOCALAPPDATA"] = $local', smoke)
        self.assertIn('$psi.EnvironmentVariables["APPDATA"] = $roaming', smoke)
        self.assertIn("DICTATE_PARAKEET_MODEL_PATH", smoke)
        self.assertIn('Join-Path $local "dictate\\ui-server.json"', smoke)
        self.assertIn('"$base/api/state"', smoke)
        self.assertIn('Authorization = "Bearer $($handshake.token)"', smoke)

    def test_windows_installer_limits_cleanup_to_the_current_user(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn('Join-Path $startupDir "Dictate.lnk"', script)
        self.assertIn('Join-Path $programsDir "Dictate Controls.lnk"', script)
        self.assertIn(r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Dictate", script)
        self.assertNotIn("Registry::HKEY_USERS", script)
        self.assertNotIn("$profilesRoot", script)
        self.assertNotIn("$hostedRoot", script)

    def test_linux_installer_creates_searchable_launcher_icon_and_autostart(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text(encoding="utf-8")

        self.assertIn("--no-startup", script)
        # --meeting is retired (#140): accepted, ignored, never installs the extra.
        self.assertIn("--meeting|--no-meeting)", script)
        self.assertNotIn('EXTRAS+=("meeting")', script)
        self.assertIn('ICON_PATH="$ICON_DIR/dictate-simple.png"', script)
        self.assertIn('install -m 644 "$SCRIPT_DIR/assets/dictate.png" "$ICON_PATH"', script)
        self.assertIn('rm -f "$ICON_DIR/dictate-controls.png" "$ICON_DIR/dictate.png"', script)
        self.assertIn('DESKTOP_PATH="$DESKTOP_DIR/dictate.desktop"', script)
        self.assertIn(
            'rm -f "$DESKTOP_DIR/dictate-settings.desktop" "$DESKTOP_DIR/Dictate.desktop" "$DESKTOP_DIR/dictate.desktop"',
            script,
        )
        self.assertIn('cat > "$DESKTOP_PATH"', script)
        self.assertIn('cat > "$AUTOSTART_DIR/dictate.desktop"', script)
        self.assertIn("X-GNOME-Autostart-enabled=true", script)
        self.assertIn("Terminal=false", script)

    def test_linux_update_script_migrates_legacy_entries_and_runs_installer(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "update.sh").read_text(encoding="utf-8")

        self.assertIn('rm -f "$DESKTOP_DIR/dictate-settings.desktop"', script)
        self.assertIn('rm -f "$ICON_DIR/dictate-controls.png" "$ICON_DIR/dictate.png"', script)
        self.assertIn('git -C "$SCRIPT_DIR" pull --ff-only', script)
        self.assertIn('AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"', script)
        self.assertIn('AUTOSTART_PATH="$AUTOSTART_DIR/dictate.desktop"', script)
        self.assertIn('UPDATE_SCOPE="user"', script)
        self.assertIn('"$SCRIPT_DIR/install.sh" --system "${args[@]}"', script)
        self.assertIn('args+=("--no-startup")', script)
        self.assertIn('"$SCRIPT_DIR/install.sh" "${args[@]}"', script)

    def test_linux_uninstaller_removes_runtime_and_preserves_data_by_default(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "uninstall.sh").read_text(
            encoding="utf-8"
        )

        self.assertIn("--remove-user-data", script)
        self.assertIn('remove_file "$DESKTOP_DIR/dictate.desktop"', script)
        self.assertIn('remove_file "$DESKTOP_DIR/Dictate.desktop"', script)
        self.assertIn('remove_file "$DESKTOP_DIR/dictate-settings.desktop"', script)
        self.assertIn('remove_file "$AUTOSTART_DIR/dictate.desktop"', script)
        self.assertIn('rm -rf "$INSTALL_DIR/venv" "$INSTALL_DIR/share/icons"', script)
        self.assertIn("Preserved user config/data", script)
        # Hardened cleanup: stop a running source daemon and remove the
        # dictate-ui-server symlink + legacy logs (still preserving user data).
        self.assertIn("stop_source_processes", script)
        self.assertIn("UI_SHELL_BIN_PATH", script)
        self.assertIn("UI_SERVER_BIN_PATH", script)
        self.assertIn('remove_file "$UI_SHELL_BIN_PATH"', script)
        self.assertIn('remove_managed_symlink "$UI_SERVER_BIN_PATH"', script)
        self.assertIn('"$INSTALL_DIR/logs"', script)

    def test_linux_installer_warns_on_packaged_conflict(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text(
            encoding="utf-8"
        )
        # Source install should warn (not silently double up) when the .deb/.rpm
        # package is already installed.
        self.assertIn('INSTALL_SCOPE="user"', script)
        self.assertIn("install_system_package", script)
        self.assertIn("dpkg-query -W -f='${Status}' dictate", script)
        self.assertIn("rpm -q dictate", script)
        self.assertIn("sudo apt remove dictate", script)

    def test_windows_update_script_migrates_legacy_shortcut_and_runs_installer(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "update-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn('Join-Path $programsDir "Dictate Controls.lnk"', script)
        self.assertIn("git -C $PSScriptRoot pull --ff-only", script)
        self.assertIn("function Stop-DictateProcesses", script)
        self.assertIn('"Dictate.exe"', script)
        self.assertIn('"dictate-ui-shell.exe"', script)
        self.assertIn('"dictate-engine.exe"', script)
        self.assertIn("$_.ExecutablePath -like '*\\Dictate\\source\\*'", script)
        self.assertIn("Wait-Process -Id $match.ProcessId -Timeout 5", script)
        self.assertIn("Could not stop running Dictate processes", script)
        self.assertIn("Stop-DictateProcesses", script)
        self.assertIn('Join-Path $PSScriptRoot "install-windows.ps1"', script)
        self.assertIn("[switch]$ForceStartup", script)
        self.assertIn("function Get-StartupShortcutPath", script)
        self.assertIn("-not (Test-Path (Get-StartupShortcutPath))", script)

    def test_windows_uninstaller_removes_discovery_entries(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "uninstall-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn('Join-Path $programsDir "Dictate.lnk"', script)
        self.assertIn('Join-Path $programsDir "Dictate Controls.lnk"', script)
        self.assertIn('Join-Path $startupDir "Dictate.lnk"', script)
        self.assertIn("function Stop-DictateProcesses", script)
        self.assertIn('"Dictate.exe"', script)
        self.assertIn('"dictate-ui-shell.exe"', script)
        self.assertIn('"dictate-engine.exe"', script)
        self.assertIn("$_.ExecutablePath -like '*\\Dictate\\source\\*'", script)
        self.assertIn("Wait-Process -Id $match.ProcessId -Timeout 5", script)
        self.assertIn("Could not stop running Dictate processes", script)
        self.assertIn("Stop-DictateProcesses", script)
        self.assertIn("[switch]$RemoveUserData", script)
        self.assertIn("User config/data preserved", script)
        self.assertIn(r"HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Dictate", script)

    def test_windows_installer_uses_supported_python_range(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("(3, 11) <= sys.version_info < (3, 13)", script)
        self.assertIn('@("-3.12")', script)
        self.assertIn("Python 3.11 or 3.12 was not found", script)

    def test_windows_installer_repairs_vc_runtime_dependency(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install-windows.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("function Ensure-VcRuntime", script)
        self.assertIn("https://aka.ms/vs/17/release/vc_redist.x64.exe", script)
        self.assertIn("Ensure-VcRuntime", script)

    def test_windows_installers_install_no_gpu_runtime(self) -> None:
        root = Path(__file__).resolve().parents[1]
        installer = (root / "install-windows.ps1").read_text(encoding="utf-8")

        for removed in ("Test-NvidiaGpu", "Ensure-OnnxCudaRuntime", "$installCuda", '"--device", "cuda"'):
            self.assertNotIn(removed, installer)
        self.assertNotIn('"install", "--upgrade", "onnxruntime-gpu', installer)
        # The only GPU package names left are the ones the cleanup removes from
        # installs made before Dictate went CPU-only.
        self.assertIn("function Remove-RetiredGpuRuntime", installer)
        self.assertIn("('onnxruntime-gpu', 'onnxruntime-directml')", installer)
        self.assertLess(
            installer.index("$removedRetiredGpuRuntime = Remove-RetiredGpuRuntime -PythonExe $venvPython"),
            installer.index('"pip", "install", "-e", $installTarget'),
        )
        # A failed uninstall must not stop the CPU package install; the CPU
        # runtime is checked after it instead.
        cleanup = installer.split("function Remove-RetiredGpuRuntime", 1)[1].split("\nfunction ", 1)[0]
        self.assertNotIn("Invoke-Checked", cleanup)
        self.assertIn("Write-Warning", cleanup)
        self.assertLess(
            installer.index('"pip", "install", "-e", $installTarget'),
            installer.index("    Assert-CpuOnnxRuntime -PythonExe $venvPython"),
        )
        self.assertIn("-RecreateVenv", installer.split("function Assert-CpuOnnxRuntime", 1)[1].split("\nfunction ", 1)[0])
        for name in ("install.ps1", "update.ps1", "update-windows.ps1", "install-windows-wizard.ps1"):
            script = (root / name).read_text(encoding="utf-8").lower()
            for marker in ("onnxruntime-gpu", "directml", "cuda doctor", "nvidia"):
                self.assertNotIn(marker, script, name)

    def test_windows_scripts_accept_and_ignore_retired_cuda_switches(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for name in ("install.ps1", "update.ps1", "update-windows.ps1", "install-windows.ps1"):
            script = (root / name).read_text(encoding="utf-8")
            # Kept as parameters so existing update commands still bind.
            self.assertIn("[switch]$ForceCuda", script, name)
            self.assertIn("[switch]$NoCuda", script, name)
            self.assertIn('Write-Host "Ignoring -ForceCuda/-NoCuda: Dictate runs on the CPU only."', script, name)
            self.assertNotIn('+= "-ForceCuda"', script, name)
            self.assertNotIn('+= "-NoCuda"', script, name)

    def test_linux_installer_ignores_retired_gpu_flags(self) -> None:
        root = Path(__file__).resolve().parents[1]
        script = (root / "install.sh").read_text(encoding="utf-8")
        self.assertNotIn("INSTALL_GPU", script)
        self.assertNotIn('EXTRAS+=("gpu")', script)
        self.assertIn("--gpu|--no-gpu)", script)
        self.assertIn('echo "Ignoring $1: Dictate runs on the CPU only." >&2', script)

    @unittest.skipIf(
        sys.platform == "win32",
        "install.sh is the Linux installer; on Windows, bash can resolve to the WSL launcher",
    )
    def test_linux_installer_runs_with_retired_gpu_flags(self) -> None:
        root = Path(__file__).resolve().parents[1]
        # Parsing stops at --help before any install step runs.
        completed = subprocess.run(
            ["bash", str(root / "install.sh"), "--gpu", "--no-gpu", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Ignoring --gpu: Dictate runs on the CPU only.", completed.stderr)
        self.assertIn("Ignoring --no-gpu: Dictate runs on the CPU only.", completed.stderr)
        self.assertNotIn("--gpu", completed.stdout)

    def test_doctor_fix_items_include_vc_runtime_hint(self) -> None:
        report = types.SimpleNamespace(
            warnings=[],
            errors=["Parakeet backend selected but onnx-asr is not importable."],
        )

        with patch("dictate.doctor.sys.platform", "win32"):
            self.assertIn(
                "Install or repair the Microsoft Visual C++ runtime, then rerun `dictate doctor`.",
                _fix_items(report),
            )

    def test_doctor_fix_items_use_linux_dependency_hint(self) -> None:
        report = types.SimpleNamespace(
            warnings=[],
            errors=["Parakeet backend selected but onnx-asr is not importable."],
        )

        with patch("dictate.doctor.sys.platform", "linux"):
            self.assertIn(
                "Run `./install.sh` or reinstall Dictate with local STT dependencies.",
                _fix_items(report),
            )

    def test_hosted_windows_bootstrap_downloads_public_source_archive(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn(f'$DictateVersion = "{RELEASE_VERSION}"', script)
        self.assertIn("https://github.com/arcforgelabs/dictate/archive/refs/tags/v$DictateVersion.zip", script)
        self.assertIn("Copy-Item -Force -LiteralPath $ArchiveUrl", script)
        self.assertIn("Invoke-WebRequest -UseBasicParsing", script)
        self.assertIn("install-windows.ps1", script)
        self.assertIn("install-windows-wizard.ps1", script)
        self.assertIn("[switch]$Wizard", script)

    def test_windows_wizard_exposes_lifecycle_actions(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "install-windows-wizard.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn("Install Dictate", script)
        self.assertIn("Update Dictate", script)
        self.assertIn("Repair launchers and runtime checks (doctor --fix)", script)
        self.assertIn("Uninstall Dictate", script)
        self.assertIn("Launch on startup", script)
        self.assertIn("Create Start Menu entry", script)
        self.assertIn("I understand Dictate has real-world risks and agree to the Arc Forge terms", script)
        self.assertIn("Support and maintenance are best-effort", script)
        self.assertIn("BeginOutputReadLine", script)
        self.assertIn("BeginErrorReadLine", script)
        self.assertIn("function Invoke-DictateUpdate", script)
        self.assertIn("$HostedWindowsUpdateUrl", script)
        self.assertIn("Updating Dictate from hosted source", script)
        self.assertIn('Test-Path (Join-Path $PSScriptRoot ".git")', script)
        self.assertIn("-WorkingDirectory $workingDirectory", script)
        self.assertIn("Add_CheckedChanged({ Sync-ShortcutOptions })", script)
        self.assertIn('$startupCheck.Enabled = $false', script)
        self.assertIn("function Get-StartupShortcutPath", script)
        self.assertIn('$InitialAction -eq "Update"', script)
        self.assertIn("$startupCheck.Checked = Test-Path (Get-StartupShortcutPath)", script)
        self.assertIn("https://arcforgelabs.github.io/dictate/terms/", script)
        self.assertIn("https://github.com/arcforgelabs/dictate#readme", script)
        self.assertIn("Please acknowledge the Dictate terms before continuing.", script)
        self.assertIn("update-windows.ps1", script)
        self.assertIn("uninstall-windows.ps1", script)
        self.assertIn("doctor --quick --fix --type-backend pynput", script)
        self.assertIn("-ForceStartup", script)
        self.assertIn("Invoke-DictateUpdate $updateArgs", script)


    def test_windows_control_restart_stops_tray_processes(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "src" / "dictate" / "windows_control.py"
        ).read_text(encoding="utf-8")

        self.assertIn("*dictate.exe* --type-backend pynput*", source)
        self.assertIn("*pythonw.exe* -m dictate --type-backend pynput*", source)

    @unittest.skipUnless(os.name == "nt", "Windows-only Save & Restart path")
    def test_restart_daemon_launches_daemon_cmd_via_cmd_wrapper(self) -> None:
        """Save & Restart must not hand CreateProcessW a bare .cmd as argv[0].

        subprocess uses CreateProcessW, which cannot execute a .cmd/.bat directly
        (WinError 193). Regression guard for that: argv[0] (what CreateProcessW
        actually executes) must be the cmd.exe interpreter, not the .cmd itself.

        It must ALSO keep relaunching the *same* dictate-daemon.cmd (rather than,
        say, `sys.executable -m dictate ...`): the daemon process this ultimately
        spawns is `dictate.exe --no-tray --type-backend pynput`, which is the
        command line the stop_script's Get-CimInstance patterns above match on
        the *next* Save & Restart. A form that changes that command line (e.g.
        routing through pythonw.exe -m dictate) would go unmatched by those
        patterns and leave a second daemon running after two restarts.
        """
        from dictate import windows_control

        with tempfile.TemporaryDirectory() as tmp:
            scripts_dir = Path(tmp) / "Scripts"
            scripts_dir.mkdir()
            daemon_cmd = scripts_dir / "dictate-daemon.cmd"
            daemon_cmd.write_text("@echo off\n", encoding="utf-8")
            fake_python = scripts_dir / "python.exe"
            fake_python.write_text("", encoding="utf-8")

            captured: dict[str, object] = {}

            def fake_popen(argv, **kwargs):
                captured["argv"] = argv
                captured["kwargs"] = kwargs
                return MagicMock()

            with (
                patch("dictate.windows_control.sys.executable", str(fake_python)),
                patch("dictate.windows_control.subprocess.run") as run,
                patch("dictate.windows_control.subprocess.Popen", side_effect=fake_popen),
            ):
                windows_control._restart_daemon()

            run.assert_called_once()
            argv = captured["argv"]
            # argv[0] is what CreateProcessW actually executes -- must not be a
            # bare .cmd/.bat.
            self.assertFalse(str(argv[0]).lower().endswith((".cmd", ".bat")))
            self.assertTrue(str(argv[0]).lower().endswith(("cmd", "cmd.exe")))
            self.assertEqual(argv[1], "/c")
            self.assertTrue(str(argv[2]).lower().endswith("dictate-daemon.cmd"))
            self.assertEqual(Path(argv[2]).resolve(), daemon_cmd.resolve())
            self.assertEqual(captured["kwargs"]["creationflags"], subprocess.CREATE_NEW_PROCESS_GROUP)

    def test_control_panel_exposes_launch_on_startup_setting(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "src" / "dictate" / "windows_control.py"
        ).read_text(encoding="utf-8")

        self.assertIn("Launch on start up", source)
        self.assertIn("startup_enabled()", source)
        self.assertIn("set_startup_enabled(self.launch_on_startup_var.get())", source)

    def test_control_panel_exposes_about_version_and_update_status(self) -> None:
        source = (
            Path(__file__).resolve().parents[1] / "src" / "dictate" / "windows_control.py"
        ).read_text(encoding="utf-8")

        self.assertIn('ttk.LabelFrame(outer, text="About"', source)
        self.assertIn("Version: {RELEASE_VERSION}", source)
        self.assertIn("Check for Updates", source)
        self.assertIn("Update", source)
        self.assertIn("DOCUMENTATION_URL", source)
        self.assertIn("TERMS_URL", source)
        self.assertIn("check_update_status()", source)
        self.assertIn("subprocess.Popen(command", source)
        self.assertIn("_update_working_directory()", source)
        self.assertIn("self.root.after(500, self.root.destroy)", source)
        self.assertIn("install-windows-wizard.ps1", source)
        self.assertIn("HOSTED_WINDOWS_UPDATE_COMMAND", source)
        self.assertIn("npm_dist_tag", source)
        self.assertIn("update.ps1 | iex", source)
        self.assertIn('(root / ".git").exists()', source)
        self.assertIn('"Update"', source)

    def test_non_windows_update_command_requires_dictate_source_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_root = Path(temp_dir) / "bad"
            good_root = Path(temp_dir) / "good"
            bad_root.mkdir()
            good_root.mkdir()
            (bad_root / "update.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (good_root / "update.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (good_root / "pyproject.toml").write_text("[project]\nname='dictate'\n", encoding="utf-8")
            (good_root / "src" / "dictate").mkdir(parents=True)

            fake_tkinter = types.ModuleType("tkinter")
            fake_tkinter.messagebox = types.SimpleNamespace()
            fake_tkinter.ttk = types.SimpleNamespace()

            with (
                patch.dict("sys.modules", {"tkinter": fake_tkinter}),
            ):
                from dictate import windows_control

            with (
                patch.object(windows_control.sys, "platform", "linux"),
                patch.object(windows_control, "_candidate_source_roots", return_value=[bad_root, good_root]),
            ):
                self.assertEqual(
                    windows_control._update_command(),
                    ["bash", str(good_root / "update.sh")],
                )

    def test_hosted_windows_update_stops_dictate_before_replacing_source(self) -> None:
        script = (Path(__file__).resolve().parents[1] / "update.ps1").read_text(
            encoding="utf-8"
        )

        self.assertIn(f'$DictateVersion = "{RELEASE_VERSION}"', script)
        self.assertIn("https://github.com/arcforgelabs/dictate/archive/refs/tags/v$DictateVersion.zip", script)
        self.assertIn("Copy-Item -Force -LiteralPath $ArchiveUrl", script)
        self.assertIn('[System.IO.Directory]::GetCurrentDirectory()', script)
        self.assertIn('$candidateSource = Join-Path $currentDirectory "source"', script)
        self.assertIn('Join-Path $candidateSource "update-windows.ps1"', script)
        self.assertIn('Join-Path $candidateSource "src\\dictate"', script)
        self.assertIn("function Stop-DictateProcesses", script)
        self.assertIn('"Dictate.exe"', script)
        self.assertIn('"dictate-ui-shell.exe"', script)
        self.assertIn('"dictate-engine.exe"', script)
        self.assertIn("$_.ExecutablePath -like '*\\Dictate\\source\\*'", script)
        self.assertIn("Wait-Process -Id $match.ProcessId -Timeout 5", script)
        self.assertIn("Could not stop running Dictate processes", script)
        self.assertIn("Stop-DictateProcesses", script)
        self.assertIn("[switch]$ForceStartup", script)
        self.assertIn('if ($ForceStartup) { $updaterArgs += "-ForceStartup" }', script)
        self.assertLess(script.index("Stop-DictateProcesses"), script.index("Remove-Item -Recurse -Force $sourceDir"))

    def test_doctor_windows_fix_repairs_startup_and_installed_apps_entries(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "src" / "dictate" / "doctor.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("Start Dictate automatically at sign-in", source)
        self.assertIn("Dictate Controls.lnk", source)
        self.assertIn(r"HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Dictate", source)

    def test_windows_tray_modifies_icon_when_recording(self) -> None:
        calls: list[tuple[int, int, int, str]] = []

        def notify_icon(message: int, data_pointer) -> int:  # noqa: ANN001
            data = ctypes.cast(data_pointer, ctypes.POINTER(_NOTIFYICONDATAW)).contents
            calls.append((message, data.uFlags, data.hIcon, data.szTip))
            return 1

        tray = WindowsTrayIcon.__new__(WindowsTrayIcon)
        tray.daemon = types.SimpleNamespace(
            active=True,
            current_backend_model=lambda: ("parakeet", "parakeet-tdt-0.6b-v2"),
        )
        tray._hwnd = 123
        tray._recording = True
        tray._shell32 = types.SimpleNamespace(Shell_NotifyIconW=notify_icon)
        tray._load_icon = lambda recording=False: 222 if recording else 111

        tray._modify_icon()

        self.assertEqual(calls[0][0], NIM_MODIFY)
        self.assertTrue(calls[0][1] & NIF_ICON)
        self.assertTrue(calls[0][1] & NIF_TIP)
        self.assertEqual(calls[0][2], 222)
        self.assertIn("recording", calls[0][3])

    def test_windows_tray_recording_callback_posts_icon_update(self) -> None:
        posted: list[tuple[int, int, int]] = []
        tray = WindowsTrayIcon.__new__(WindowsTrayIcon)
        tray._hwnd = 123
        tray._recording = False
        tray._user32 = types.SimpleNamespace(
            PostMessageW=lambda hwnd, message, wparam, lparam: posted.append(
                (message, wparam, lparam)
            )
        )

        tray._on_recording_changed(True)

        self.assertTrue(tray._recording)
        self.assertEqual(posted, [(WM_RECORDING_CHANGED, 1, 0)])

    def test_windows_tray_recording_message_refreshes_icon(self) -> None:
        modified_states: list[bool] = []
        tray = WindowsTrayIcon.__new__(WindowsTrayIcon)
        tray._recording = False
        tray._modify_icon = lambda: modified_states.append(tray._recording)

        result = tray._window_proc(123, WM_RECORDING_CHANGED, 1, 0)

        self.assertEqual(result, 0)
        self.assertEqual(modified_states, [True])


    def test_npm_package_exposes_public_installer_shim(self) -> None:
        package_json = (Path(__file__).resolve().parents[1] / "package.json").read_text(
            encoding="utf-8"
        )

        self.assertIn('"name": "@arcforgelabs/dictate"', package_json)
        self.assertIn(f'"version": "{RELEASE_VERSION}"', package_json)
        self.assertIn('"dictate-install": "npm/dictate-lifecycle.mjs"', package_json)
        self.assertIn('"access": "public"', package_json)
        self.assertIn('"provenance": false', package_json)



    def test_bundle_workflows_need_no_huggingface_token(self) -> None:
        # The token was only for staging the gated pyannote model, which went
        # with Meeting (#140). Parakeet v2 int8 is public.
        root = Path(__file__).resolve().parents[1]
        for workflow in sorted((root / ".github" / "workflows").glob("*.yml")):
            self.assertNotIn("DICTATE_HF_TOKEN", workflow.read_text(encoding="utf-8"), workflow.name)


if __name__ == "__main__":
    unittest.main()
