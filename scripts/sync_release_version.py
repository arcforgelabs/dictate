#!/usr/bin/env python3
"""Synchronize Dictate release metadata from one CalVer version."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import calver


ROOT = Path(__file__).resolve().parents[1]
CALVER_RE = calver.VERSION_RE
PREVIEW_RE = re.compile(r"(?P<base>[^-]+)-(?P<channel>dev|beta)\.(?P<build>[1-9]\d*)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Synchronize Dictate release metadata")
    parser.add_argument(
        "version",
        nargs="?",
        help="CalVer release version YYYY.M.N, e.g. 2026.10.3 (default: the next release)",
    )
    parser.add_argument(
        "--today",
        type=calver.parse_today,
        default=None,
        help="UTC release date, YYYY-MM-DD (default: today). Only the month is used.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if files are not already synchronized; do not write changes",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="stamp a Windows test checkout with YYYY.M.N-dev.K or YYYY.M.N-beta.K",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    version = args.version
    if args.preview:
        if _parse_preview(version or "") is None:
            raise SystemExit("expected a preview version such as 2026.12.2-dev.1 or 2026.12.2-beta.1")
    elif version:
        _require_calver(version)
    if not args.check and not args.preview:
        # Writing starts a release, so the version must be the next count this month.
        try:
            tags = calver.git_tags()
            version = version or calver.next_version(tags, args.today)
            calver.require_next(version, tags, args.today)
        except calver.ReleaseVersionError as exc:
            raise SystemExit(f"{exc} Run `git fetch --tags` if tags are missing.") from exc
    elif not version:
        raise SystemExit("--check needs a VERSION")

    changes = _planned_changes(version)
    if args.check:
        stale = [str(path.relative_to(ROOT)) for path, before, after in changes if before != after]
        if stale:
            raise SystemExit("release metadata is stale:\n" + "\n".join(stale))
    else:
        for path, before, after in changes:
            if before != after:
                path.write_text(after, encoding="utf-8")

    print(f"release metadata synchronized: {version}")
    return 0


def _planned_changes(version: str) -> list[tuple[Path, str, str]]:
    preview = _parse_preview(version)
    if preview:
        base, channel, build = preview.groups()
        # Python packages use PEP 440. Keep the OpenClaw-style label in the app.
        python_version = f"{base}.dev{build}" if channel == "dev" else f"{base}b{build}"
        wix_version = _msi_safe_version(base)
    else:
        python_version = version
        wix_version = _msi_safe_version(version)
    changes: list[tuple[Path, str, str]] = []

    for directory in ("ui", "ui-shell"):
        changes.append(
            _json_change(
                ROOT / directory / "package-lock.json",
                lambda data: _set_package_lock_versions(data, version),
            )
        )

    regex_replacements = {
        ROOT / "package.json": [(r'(?m)^  "version": "[^"]+",', f'  "version": "{version}",')],
        ROOT / "ui" / "package.json": [
            (r'(?m)^  "version": "[^"]+",', f'  "version": "{version}",')
        ],
        ROOT / "ui-shell" / "package.json": [
            (r'(?m)^  "version": "[^"]+",', f'  "version": "{version}",')
        ],
        ROOT / "pyproject.toml": [(r'(?m)^version = "[^"]+"', f'version = "{python_version}"')],
        ROOT / "ui-shell" / "src-tauri" / "Cargo.toml": [
            (r'(?m)^version = "[^"]+"', f'version = "{version}"')
        ],
        ROOT / "ui-shell" / "src-tauri" / "tauri.conf.json": [
            (r'(?m)^  "version": "[^"]+",', f'  "version": "{version}",'),
            (
                r'(?m)^        "version": "[^"]+",',
                f'        "version": "{wix_version}",',
            ),
        ],
        ROOT / "src" / "dictate" / "version.py": [
            (r'RELEASE_VERSION = "[^"]+"', f'RELEASE_VERSION = "{version}"'),
            (r'PACKAGE_VERSION = "[^"]+"', f'PACKAGE_VERSION = "{python_version}"'),
        ],
        ROOT / "install.ps1": [
            (r'\$DictateVersion = "[^"]+"', f'$DictateVersion = "{version}"')
        ],
        ROOT / "update.ps1": [
            (r'\$DictateVersion = "[^"]+"', f'$DictateVersion = "{version}"')
        ],
        ROOT / "ui" / "src" / "App.jsx": [
            (r'const DEFAULT_VERSION = "[^"]+";', f'const DEFAULT_VERSION = "{version}";')
        ],
    }
    for path, replacements in regex_replacements.items():
        changes.append(_regex_change(path, replacements))

    return changes


def _json_change(path: Path, mutate) -> tuple[Path, str, str]:  # noqa: ANN001
    before = path.read_text(encoding="utf-8")
    data = json.loads(before)
    mutate(data)
    after = json.dumps(data, indent=2) + "\n"
    return path, before, after


def _regex_change(path: Path, replacements: list[tuple[str, str]]) -> tuple[Path, str, str]:
    before = path.read_text(encoding="utf-8")
    after = before
    for pattern, replacement in replacements:
        after, count = re.subn(pattern, replacement, after)
        if count == 0:
            raise SystemExit(f"{path.relative_to(ROOT)} did not match {pattern!r}")
    return path, before, after


def _set_package_lock_versions(data: dict, version: str) -> None:
    data["version"] = version
    packages = data.get("packages")
    if isinstance(packages, dict) and "" in packages:
        packages[""]["version"] = version


def _parse_preview(version: str) -> re.Match[str] | None:
    match = PREVIEW_RE.fullmatch(version)
    return match if match and CALVER_RE.fullmatch(match["base"]) else None


def _msi_safe_version(public_version: str) -> str:
    base, separator, sequence = public_version.partition("-")
    year, month, count = [int(part) for part in base.split(".")]
    patch_sequence = int(sequence) if separator else 0
    return f"{year - 2000}.{month}.{count}.{patch_sequence}"


def _require_calver(version: str) -> None:
    if not CALVER_RE.fullmatch(version):
        raise SystemExit(f"expected CalVer YYYY.M.N or legacy correction YYYY.M.N-K, got: {version}")


if __name__ == "__main__":
    raise SystemExit(main())
