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

Run **Windows bundles** from GitHub Actions or use the artifacts on a pull
request that changes the app or Windows packaging. The workflow builds x64
MSI and NSIS installers and an MSIX package for the existing Store listing.
It checks version metadata, starts the packaged engine and records SHA-256
checksums for the installers and desktop executable.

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
