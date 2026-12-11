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
   (either a 64-character hex Ed25519 seed or a path readable on the runner),
   restricted to the `main` deployment branch. Then set repository variable
   `CLIPPER_SIGNING_ENVIRONMENT_READY=true`.
   **Do not store the signing key as a repository or organization secret.** A
   workflow cannot tell where a `secrets.CLIPPER_SIGNING_KEY` value came from, so
   only environment-scoped storage plus environment reviewers limits the key.
2. **Protected publication environment.** Create `clipper-release-publication`
   with required reviewers, also restricted to `main`. Then set repository
   variable `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true`.
3. **Repository main protection.** Protect `refs/heads/main` (required pull
   requests and reviews, no force pushes or deletion) and restrict who may
   dispatch workflows and merge release-critical changes. This is a GitHub-side
   setting the workflow cannot verify.
4. **Packaged QA harness.** Commit and independently review
   `.github/release/qa-packaged/run.ps1` and its compact runtime module per
   `.github/release/qa-packaged/CONTRACT.md`. Full-only and the compact
   apply/relaunch/forced-refusal/automatic-fallback proof are implemented; they
   still require a real hosted run before publication is considered ready.

At authoring time no repository-level signing secret and no protected
environment existed. Both repository variables are absent. The `signing-gate`
and `publication-gate` jobs therefore fail before any build, signing, or
environment reference, so the run cannot look green. Do not set either
variable until the matching protection and secret exist.

### Trusted source binding

The dispatch workflow YAML is read from `refs/heads/main`. A `trusted-source`
job runs before `plan`, `build`, `sign` and `signed-qa` and requires all of:

- `github.ref == refs/heads/main`, `workflow_dispatch`, `hatermedia/clipper`
  and a GitHub-hosted runner;
- the requested `source_commit` to be a full 40-character lowercase SHA;
- `source_commit == github.sha`, the exact commit the dispatch selected on
  `main`.

Every trusted checkout uses `${{ github.sha }}`, never the dispatched input or
an artifact-provided ref. A release commit therefore cannot substitute its own
validation, signing or QA scripts for the reviewed `main` scripts. Each of
`plan`, `build`, `sign` and `signed-qa` re-asserts that its plan's
`source_commit` equals `GITHUB_SHA` before doing privileged work.

Third-party actions are pinned to immutable upstream commit SHAs (verified with
`git ls-remote` against their release tags) with the upstream version in a
comment. They are not floating major-version refs. See the pins in
`release-future.yml`.

These checks and repository variables are workflow **attestations**, not proof
that GitHub-side protection or environment isolation is configured. Protect
`main`, review these workflows as release-critical, and confirm the GitHub
settings themselves.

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

- `source_commit`: the exact full 40-character commit the dispatch selected on
  `main` (`github.sha`). It must equal that dispatch commit; an older ancestor,
  a branch name, or any other ref is rejected before checkout.
- `version` and `release_tag`: exact `MAJOR.MINOR.PATCH` / `vMAJOR.MINOR.PATCH`.
- `mode`: `full-only` or `compact`.
- For `compact`, also the exact published base:
  `base_version`, `base_release_tag`, and SHA-256 pins for the base
  `ClipperManifest-<base>.json`, `SHA256SUMS-<base>.txt`, `.sig`, and
  `clipper-<base>-windows-x64-native.zip`.

For `full-only`, every base field must be empty. The plan step rejects mixed
input before any build work.

The source commit must be the dispatch commit on `main`, and that commit must
already contain this automation. The signing and QA jobs execute their scripts
from the trusted checkout of `github.sha`, not from a release-selected ref and
not from a mutable branch.

The run:

1. Validates `source_commit == github.sha`, the tree is clean, the version
   matches `__init__.py`, `pyproject.toml` and the release notes, and
   `UPDATE_PUBLIC_KEYS` is exactly the pinned release key.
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
unsigned fallback. The uploaded build is treated strictly as data: the signing
job executes only scripts from its trusted `github.sha` checkout and never runs
a script or executable supplied inside the artifact.

The unprivileged `signed-qa` job re-runs `verify_release.py`,
`prepare_compact_release.py publish-check`, compact `verify-staged`, the
checksum/portable/manifest checks, BUILD_INFO and launcher provenance, and the
Setup interlock marker. It then runs the packaged QA harness on the disposable
hosted runner. Static signature checks are reported honestly as static QA, never
as installed-app QA.

The packaged harness refuses to run with any credential present, requires a
clean disposable profile, authenticates the exact signed target against the
signed checksums and the static QA report, and performs a real silent install,
offscreen `--smoke-test`, installed and portable payload parity, stable-launcher
parity, and a silent uninstall that proves unrelated user sentinels survive. It
also recomputes `plan_sha256`, `build_report_sha256` and
`signing_report_sha256` from the exact signed evidence bytes and carries them in
the packaged report.

For compact mode it additionally authenticates the exact public base installer,
manifest, checksums, signature and portable tree against the dispatch pins, then
runs the packaged runtime proof on the disposable hosted runner: base install,
app-side stage/consent, real launcher apply/relaunch, a forced first-rename
refusal with the signed base intact, the launcher relaunching the prior app, one
automatic signed full-installer handoff, and the final target app with payload
parity and user sentinels. Before any packaged process starts, a bounded Windows
PowerShell 5.1 preflight records the inherited `pwsh` module-path contamination
and a clean in-box Desktop-module control run, and proves the exact staged
envelope digest in that product-inherited environment. Only the verified module
root is scoped, only around product process creation (installer, launcher,
Python driver, uninstaller), and the harness keeps its own `pwsh` path; no
product file, wrapper, shim, TLS bypass or signature bypass is introduced. The
transport fixture trusts a per-process temporary CA only, never a runner trust
store, and never disables TLS or the product's Ed25519 check. No static report is
accepted as a substitute. Every reachable outcome writes
`qa-packaged-report.json`, and any failure or inconclusive check exits non-zero.

`compact` publication requires all six compact runtime checks
(`base_authenticated`, `compact_runtime`, `compact_apply_relaunch`,
`automatic_full_fallback`, `fallback_once`, `fallback_no_manual_restart`) to be
strict booleans. The packaged report also carries the authenticated base
manifest/installer/checksums/signature/portable pins. The publisher requires the
three signed-envelope digests as mandatory fields, compares every plan-pinned
base digest, and joins the unpinned base installer digest to
`base-authenticate.json`, whose plan-pinned inputs it re-checks. That join is QA
evidence, not an independent download of the base checksum file.

Both pure harness contract suites (`qa_tools/Test-CompactContract.ps1` and
`qa_tools/test_contract_shapes.py`) run in the unprivileged `plan` preflight job
with synthetic temp files and stubs only. They never run in the signing job and
never build, install, launch, activate or read key material.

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
  their `main` deployment-branch restriction, and the environment-scoped signing
  secret. Do not add a repository-scoped signing secret.
- Confirm on GitHub that `main` is protected (reviews, no force push/delete) and
  that only intended operators may dispatch. These are external settings; the
  workflow gates are attestations, not proof.
- Independently review the packaged QA harness, including the compact runtime
  proof, in a real hosted run against a disposable base/target pair. Confirm the
  forced-refusal hold is released before Setup, the launcher (not the harness)
  relaunches the prior app, exactly one signed full installer is fetched and
  started, and the final target app plus user sentinels are verified.
- Confirm the publication gate's compact base join on a real run: the publisher
  compares every plan-pinned base digest and joins the base installer digest to
  `base-authenticate.json`. It does not re-download the base checksum file, so
  that join is QA evidence rather than an independent hash.
- Dry-run the plan/build/sign/static-QA chain against a future release commit
  on `main` with a non-public version and a custodian-approved test key; do not
  sign frozen current artifacts.
- Confirm on GitHub that a missing repository variable fails the gate without
  creating an environment, and that compact packaged QA fails closed on any
  unproven runtime check, hold timing failure or missing signed-evidence binding.
- Re-run the full source suite and static workflow contract tests.
