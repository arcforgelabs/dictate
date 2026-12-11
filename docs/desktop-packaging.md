# Desktop packaging and CI

Dictate builds packages for Linux and Windows 11. Package builds use public
dependencies and GitHub-hosted runners.

## Source install

On Ubuntu run `./install-ubuntu.sh` from a trusted checkout. The generic
`./install.sh` uses a per-user virtual environment and can install without
building the UI via `--no-ui`. Model preparation downloads the public local
Parakeet model; transcription itself is offline. See script `--help` for
flags before opting out of checks or model preparation.

## Local native package

`scripts/build-linux-desktop.sh` reuses the existing Tauri/PyInstaller build:

```bash
sudo apt-get install -y libwebkit2gtk-4.1-dev libgtk-3-dev \
  libayatana-appindicator3-dev librsvg2-dev build-essential curl wget file \
  libssl-dev libxdo-dev python3-dev portaudio19-dev rpm
DICTATE_BUNDLES=deb ./scripts/build-linux-desktop.sh
```

Install Rust/Cargo and npm first. The builder can also produce RPM/AppImage
artifacts; the native packages use an onedir engine, while AppImage uses
onefile. Build output is under `ui-shell/src-tauri/target/release/bundle/`.
No GitHub release or Store submission occurs when this local script runs.

## Source checks

CI uses GitHub-hosted Ubuntu runners for Python 3.11/3.12 tests, real X11 and
Wayland clipboard checks, UI tests/build/server smoke, Rust shell build/tests,
and Python/npm package validation. Secret scanning and the path-scoped offline
privacy proof remain.

The manual `desktop-bundle.yml` workflow retains the existing Linux builder,
checks that removed meeting runtimes are absent and measures a frozen-engine
cold start. It uploads temporary CI artifacts/logs only. A placeholder engine
in source CI proves shell compilation, not the packaged engine's runtime.

## Windows 11 packages

Run **Windows bundles** in GitHub Actions to check Windows packaging. It
defaults to a development build. Set **preview_version** to check a specific
dev or beta version. Pull requests check both the preview installer and
Store packaging. Preview installers are kept out of the public repository's
downloadable artifacts.

Select **release_build** to prepare the stable x64 MSI and NSIS installers
and the MSIX package for the existing Store listing. Both use the same app
version from the checkout. The workflow checks the version, starts the
packaged engine and records SHA-256 checksums.

To make an installer for private testing, run these commands in a disposable
Windows checkout. Use the next release version with a `-dev.K` or `-beta.K`
suffix and give each new build its own number.

```powershell
python scripts/sync_release_version.py --preview 2026.12.2-dev.1
.\scripts\build-windows-desktop.ps1
```

The version appears in **About** and in the setup EXE filename. For example,
`Dictate_2026.12.2-dev.1_x64-setup.exe`. The stamp changes files in that checkout.
Commit release versions through the normal release process.

Select **Build the system-wide live text NSIS installer** on a manual run for
the x64 Windows live text build. To build it locally, run
`scripts/build-windows-desktop.ps1 -WithInlineText` from an x64 Visual Studio
Developer PowerShell. The installer requires administrator access and registers
the Windows text service from the default Program Files installation folder.
Compatible editors show and revise the draft during dictation. Other writable
editors receive the final transcript on release.

Test install, launch, Right Ctrl dictation and upgrade with saved settings
and history on Windows 11 before offering an update. Use the Store MSIX for
public distribution so Microsoft handles signing during certification. See
the [release policy](RELEASING.md).

### WSL desktop apps

Dictate automatically chooses the private WSL route when the focused WSLg
window matches an editable field in a compatible Linux app. This route
commits the final transcript on release. If the field loses focus or its
caret or selection changes, the transcript remains in Dictate history.
Dictate tries the private input method first. With only a private
accessibility session available, it can try a temporary Windows clipboard
paste. It first verifies the field and requires a complete clipboard backup.
It restores the backup after an insertion acknowledgment or a short timeout
and keeps any newer copy. An app with no confirmed editable field receives
no paste shortcut.

An independently launched app can provide a private accessibility session.
It advertises the socket through `AT_SPI_BUS_ADDRESS` and keeps that socket
inside a same-user private directory under its Linux runtime directory.
Dictate discovers the session when needed.

For disposable development tests, the engine can launch a Linux app with a
private input method and accessibility session:

```text
dictate-engine.exe wsl-launch --distribution <distro> --user <user> -- <app> <args>
```

On Debian and Ubuntu, the test launcher uses `python3-gi`, `gir1.2-ibus-1.0`,
`ibus`, `ibus-gtk3`, `dbus` and `at-spi2-core`. The initial supported target
is GTK 3 and WebKitGTK.
