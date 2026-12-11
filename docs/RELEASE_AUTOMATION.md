# Future manual release automation

Status: **future-only, not release-ready, not armed.** It is an opt-in,
manually dispatched path alongside the existing tag release and offline E2E
gates. It does not replace `release.yml`, the tag-push path, the historical
manual recovery path, or `docs/E2E_0.9.10.md`.

## What it adds

| Workflow | Trigger | Permissions | Purpose |
| --- | --- | --- | --- |
| `release-future.yml` | manual dispatch from `main` only | read-only | plan → launcher-aware unsigned Windows build → protected signing → unprivileged signed QA |
| `release-publish.yml` | separate manual dispatch from `main` only | `contents: write` | re-verify a signed, QA-passed run and publish a draft only after approval |

`release-future.yml` never runs on a push, tag, schedule, or other branch. It
cannot publish anything. `release-publish.yml` never triggers automatically and
never creates a tag.

## Hard prerequisites (not configured by this change)

1. **Protected signing environment.** Create `clipper-release-signing` with
   required reviewers and an **environment secret** `CLIPPER_SIGNING_KEY`
   (either a 64-character hex Ed25519 seed or a path readable on the runner).
   Then set repository variable `CLIPPER_SIGNING_ENVIRONMENT_READY=true`.
2. **Protected publication environment.** Create `clipper-release-publication`
   with required reviewers. Then set repository variable
   `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true`.
3. **Packaged QA harness.** Commit and review
   `.github/release/qa-packaged/run.ps1` per
   `.github/release/qa-packaged/CONTRACT.md`.

At authoring time no repository-level signing secret and no protected
environment existed. Both repository variables are absent. The `signing-gate`
and `publication-gate` jobs therefore fail before any build, signing, or
environment reference, so the run cannot look green. Do not set either
variable until the matching protection and secret exist.

### Why a repository variable and not just `environment:`

An environment name is not a protection boundary. If a workflow references an
environment that does not exist, GitHub may create it without protection rules.
The admin-controlled repository variable is an explicit provisioning gate that
fails the run before the environment is referenced, preventing an accidental
dispatch from auto-creating and using an unprotected environment. The workflow
cannot verify protection rules with its token, so the variable is an operator
attestation, not cryptographic proof. Protect `main` and review changes to
these workflows and scripts as release-critical.

## Dispatch: build, sign and QA only

Run `release-future` from `main` with:

- `source_commit`: the exact full 40-character commit on `main`.
- `version` and `release_tag`: exact `MAJOR.MINOR.PATCH` / `vMAJOR.MINOR.PATCH`.
- `mode`: `full-only` or `compact`.
- For `compact`, also the exact published base:
  `base_version`, `base_release_tag`, and SHA-256 pins for the base
  `ClipperManifest-<base>.json`, `SHA256SUMS-<base>.txt`, `.sig`, and
  `clipper-<base>-windows-x64-native.zip`.

For `full-only`, every base field must be empty. The plan step rejects mixed
input before any build work.

The exact source commit must already contain this automation (merged on
`main`): the signing and QA jobs execute their scripts from that commit, not
from a mutable branch. A release commit older than the automation fails the
plan closed.

The run:

1. Validates the exact source commit is an ancestor of the main dispatch
   commit, the tree is clean, the version matches `__init__.py`,
   `pyproject.toml` and the release notes, and `UPDATE_PUBLIC_KEYS` is exactly
   the pinned release key.
2. Builds on `windows-latest` with the validated toolchain: Python 3.13,
   PyInstaller 6.22.3, PySide6 6.12.0, hash-pinned NSIS 3.11, hash-pinned FFmpeg
   9.1, and the pinned GPL corresponding-source tarballs.
3. Builds and provisions the stable launcher, then the unsigned installer with
   `-EmitCompactManifest -StableLauncherSource ... -EnableRecovery
   -SetupInterlock`. It never passes `-SigningKey`.
4. In `compact` mode, downloads the exact published base assets and
   authenticates them against the dispatch pins and the base checksum list
   before extracting. Compact staging must report `base_authenticated: true`,
   `target_authenticated: false`, `releasable: false`, and
   `setup_interlock_protocol: 1`.
5. Uploads only the unsigned release set and evidence. A `.sig`, private-key
   file, or unexpected checksum entry fails the job.

The protected `sign` job downloads that artifact, re-verifies the plan, build
report and every digest, derives the public key from the provisioned seed, and
requires it to equal the pinned key `6af383ab…717b`. It signs only
`SHA256SUMS-<version>.txt`, re-verifies the signature, rejects a mutated
checksum file, scans uploadable files for the seed, and removes the temporary
key in `finally`. If `CLIPPER_SIGNING_KEY` is absent, the job fails; there is no
unsigned fallback.

The unprivileged `signed-qa` job re-runs `verify_release.py`,
`prepare_compact_release.py publish-check`, compact `verify-staged`, the
checksum/portable/manifest checks, BUILD_INFO and launcher provenance, and the
Setup interlock marker. It then runs the packaged QA harness. **Today that
harness is absent, so this step throws and publication stays blocked.** Static
signature checks are reported honestly as static QA, never as installed-app QA.

## Dispatch: publication

Only after a successful `release-future` run with both QA artifacts:

Run `release-publish` from `main` with the same exact source commit, version,
mode, tag and base pins, plus the successful `run_id`.

The publish job:

1. Requires `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true` and the
   `clipper-release-publication` environment approval.
2. Requires the referenced run to be `completed/success`, dispatch-triggered,
   named `release-future`, from `main`.
3. Downloads the signed artifact, static QA report, and packaged QA report.
   Publication fails if any is missing or does not prove the same commit,
   version, mode, tag, installer and portable hashes, with `install`,
   `smoke_test`, `uninstall`, and `payload_parity` all true.
4. Re-runs the signature and publish gates on the publication runner.
5. Requires the remote tag to still resolve to the exact source commit and the
   release to not already exist.
6. Creates a **draft**, re-downloads every asset and compares SHA-256, then
   clears the draft flag with `--latest`. It never creates a tag, never uses
   `--clobber`, and never deletes a release. A failure leaves a non-public
   draft.

## Preserved existing paths

`release.yml` is untouched. Its tag-push build/publish and its guarded manual
recovery dispatch remain the current production route. `compact-assets-gate.yml`,
`docs/E2E_0.9.10.md`, and the offline custodian/key workflow remain the
authoritative historical/manual gates. This future pipeline is additional and
opt-in.

## Remaining validation before calling it release-ready

- Configure and review both protected environments, their required reviewers,
  and the environment-scoped signing secret.
- Implement and independently review the packaged QA harness.
- Dry-run the plan/build/sign/static-QA chain against a future release commit
  on `main` with a non-public version and a custodian-approved test key; do not
  sign frozen current artifacts.
- Confirm on GitHub that a missing repository variable fails the gate without
  creating an environment, and that the packaged-QA step fails closed.
- Re-run the full source suite and static workflow contract tests.
