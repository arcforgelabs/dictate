# Source and local-build security

Dictate uses read-only CI builds for Linux and Windows packages.
There is no release/npm/Store publishing workflow, business docs-sync token
consumer or organization self-hosted runner in the active source pipeline.

## Checks and authority

- Source CI, privacy proof, secret scanning and both bundle workflows run
  on GitHub-hosted runners with read-only contents permission.
- These workflows cannot publish releases/packages or obtain OIDC publishing
  tokens. Downloadable CI artifacts are temporary build evidence, not an
  official release.
- The retained native maintainer-command reaction uses GITHUB_TOKEN only for
  issue/PR reactions. Org-App Barnacle/Labeler callers are removed, not ported
  or granted personal-account credentials. Central fleet routing remains under
  the bot fleet owner's custody.
- A source merge never authorizes a release, official deployment, credential
  grant, Store API mutation or service stop.

## Local and historical consumers

Linux source installation prepares a public Parakeet model without a provider
credential; transcription stays local. A local build uses the existing
Tauri/PyInstaller scripts. Inspect source before running install/build scripts.

Existing installed apps still use historical npm/GitHub update channels. The
updater's digest verification and package identity remain unchanged. Existing
release artifacts and signatures are preserved. The Windows bundle workflow
uses the existing direct and MSIX builders. Store submission automation
remains retired.

Repository/environment secrets, app grants and Store/signing identities are
not deleted or copied by source workflow removal. No new credential is needed
to restore removed enterprise-style lanes; any future publishing goal needs
its own explicit review and authority. See [personal transfer](personal-ownership-transfer.md).
