# Versioning and historical releases

Dictate retains its existing CalVer versions and package identity. There is no
automated publishing pipeline or official deployment; current development is
Linux and Windows source work. See [source/release policy](RELEASING.md).

## Source metadata

Keep pyproject.toml, package.json and src/dictate/version.py consistent. Run
`python scripts/release_check.py` and `npm run changelog:check`.
Stable releases use `YYYY.M.N` and Git tags use `vYYYY.M.N`, as in ArcForge
Platform. The first release each UTC month uses `N=1`. Each later stable
release, including a fix, takes the next number. Historical correction suffixes
remain readable. Run `python scripts/calver.py next` to pick the next version
and `python scripts/sync_release_version.py` to prepare its metadata on the
`release/YYYY.M.N` branch.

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
