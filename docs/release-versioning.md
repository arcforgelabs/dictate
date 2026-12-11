# Versioning and historical releases

Dictate retains its existing CalVer versions and package identity. There is no
automated publishing pipeline or official deployment; current development is
Linux and Windows source work. See [source/release policy](RELEASING.md).

## Source metadata

Keep pyproject.toml, package.json and src/dictate/version.py consistent. Run
`python scripts/release_check.py` and `npm run changelog:check`.
Versions use YYYY.M.N, where N is the release count in the month; existing
correction suffixes remain readable. Do not bump a version just to merge a
pipeline cleanup.

## Windows test builds

- Development installer: `YYYY.M.N-dev.K`, for work still in progress.
- Beta installer: `YYYY.M.N-beta.K`, for testing a release candidate.
- Stable app: `YYYY.M.N`, shared by the direct and Store builds.

`N` is the target release number for the month. `K` identifies the preview.
Number manually prepared previews from 1 for each kind. Automated dev builds
use the GitHub Actions run number. Preview labels do not advance the stable
release count. Windows requires a separate numeric version inside the Store
package. See [how to build a test installer](desktop-packaging.md#windows-11-packages).

## Historical distribution compatibility

Existing npm `@arcforgelabs/dictate` versions and latest/unstable dist-tags,
jsDelivr bootstraps, GitHub releases/tags/assets and updater behavior remain
unchanged. New source is not automatically published to any of those channels.
The old unstable shim tags are not full releases.

Split changelog tooling remains useful for historical records and an explicitly
authorized future release. CONTRIBUTING.md owns the format. Release-note and
contribution-record history is not rewritten by platform-support changes.

A future publisher must independently validate its custody, trusted-publisher
permissions, source provenance, Linux installation/update behavior and release
notes. See the [Windows 11 package checks](desktop-packaging.md#windows-11-packages)
before preparing a Store update.
