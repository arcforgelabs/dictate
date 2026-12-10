# Source and release policy

Dictate is an open-source personal app for Linux and Windows 11. There is no
release schedule or automated GitHub, npm or Store publisher.

## Supported path

Develop and run from a trusted checkout using the Linux installers. CI checks
Python, the Linux UI/shell, package metadata, clipboard integration and secrets.
The Linux and Windows bundle workflows build downloadable CI artifacts.
The Windows workflow produces unsigned direct installers for testing and
an unsigned MSIX for the existing Microsoft Store product.

Use Partner Center to submit a tested MSIX to the existing product after
maintainer approval. Microsoft handles MSIX signing during Store certification.

## Product site and policies

[GitHub Pages](https://arcforgelabs.github.io/dictate/) hosts the product page,
privacy policy and terms. Edit the pages on `master` through a pull request.
The [Pages check](../.github/workflows/dictate-pages.yml) checks the rendered
pages. After a review, publish by copying the contents of `site/` and
`docs/dictate-privacy-policy.md` and `docs/dictate-terms.md` to the root of
the `gh-pages` branch. GitHub Pages builds that branch.

Use the URLs in [the Store listing notes](msstore-listing.md) in Partner Center.

## Existing distributions

Historical GitHub Releases, tags, assets, npm versions/dist-tags and Store
identifiers remain intact. Their availability supports old installations; it
is not a promise that those snapshots contain current source. No package is
renamed or deprecated. Do not overwrite existing signed binaries.

A future public release requires an explicit maintainer decision and a focused,
reviewed publishing change. It is not part of routine source merges. Preserve
version consistency and the split changelog rules in CONTRIBUTING.md; normal
PRs do not edit release notes. See [versioning](release-versioning.md).

## Retired paths

Direct installer signing, the organization Windows release-gate runner,
automated Store submission, npm publishing and the business docs mirror
remain retired. The old workflows and runbooks are historical references.
