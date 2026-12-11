# Future no-key manual release automation

Status: **future-only, not release-ready, not armed.** It is an opt-in,
manually dispatched path alongside the existing tag release and offline E2E
gates. It does not replace `release.yml`, the tag-push path, the historical
manual recovery path, or `docs/E2E_0.9.10.md`.

The pipeline has **no signing key in GitHub at any point**. `release-future.yml`
emits a signing request only, an approved outbound local signer signs the exact
checksum bytes on the operator's machine, `release-sign-response.yml` joins the
detached signature and re-runs QA, and `release-publish.yml` publishes only the
resulting provenance-verified response. There is no secret fallback and no
unsigned publication fallback.

## What it adds

| Workflow | Trigger | Permissions | Purpose |
| --- | --- | --- | --- |
| `release-future.yml` | manual dispatch from `main` only | read-only | plan → launcher-aware unsigned Windows build → protected no-key signing request |
| `release-sign-response.yml` | separate manual dispatch from `main` only | read-only | separate response approval → import one detached signature → signed static and packaged QA → signed bundle, QA reports and provenance |
| `release-publish.yml` | separate manual dispatch from `main` only | `contents: write` | verify the published response run, provenance and every digest, then publish a verified draft |

`release-future.yml` never runs on a push, tag, schedule, or other branch. It
cannot sign or publish anything. `release-sign-response.yml` never signs, never
reads a key, never writes a tag or release and never pushes. The approved
outbound local signer is not a workflow: it is a separate operator action on the
signing machine. `release-publish.yml` never triggers automatically and never
creates a tag.

## Approved outbound local signer

Signing is deliberately out of band. The operator runs the approved outbound
local signer from `.github/release/offline-signer/` on the signing machine
against one reviewed request artifact. The signer:

- verifies the exact request, attestation, run, environment, checksum bytes and
  release state before any key use;
- produces exactly one canonical 129-byte Ed25519 signature over the exact
  `SHA256SUMS-<version>.txt` bytes;
- has **no broker permissions** and no inbound listener: it cannot dispatch,
  upload, comment, tag, publish, create a secret or modify repository settings;
- leaves the signature and its report in the local outbox for a separate manual
  response approval.

No key, seed, token, credential blob or signing step is added to GitHub or to
the repository by this pipeline. The request and response artifacts are data
only; no workflow imports or executes a file from them.

## Hard prerequisites (not configured by this change)

1. **Protected request environment.** Create `clipper-release-sign-request` with
   required reviewers and a `main` deployment-branch restriction. Then set
   repository variable `CLIPPER_SIGN_REQUEST_ENVIRONMENT_READY=true`. The
   environment needs no signing secret: the key never enters GitHub.
2. **Protected response approval.** The `release-sign-response` dispatch is a
   separate manual approval of one exact request/signature pair. It runs
   read-only, needs no environment secret and has no broker permissions.
   **Do not store the signing key as a repository or organization secret**, and
   do not create a signing environment secret; there is nothing for it to hold.
3. **Protected publication environment.** Create `clipper-release-publication`
   with required reviewers and a `main` deployment-branch restriction. Then set
   repository variable `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true`.
4. **Repository main protection.** Protect `refs/heads/main` (required pull
   requests and reviews, no force pushes or deletion) and restrict who may
   dispatch workflows and merge release-critical changes. This is a GitHub-side
   setting the workflow cannot verify.
5. **Packaged QA harness.** Commit and independently review
   `.github/release/qa-packaged/run.ps1` and its compact runtime module per
   `.github/release/qa-packaged/CONTRACT.md`. Full-only and the compact
   apply/relaunch/forced-refusal/automatic-fallback proof are implemented; they
   still require a real hosted run before publication is considered ready.

**Actual setup remains unprovisioned.** At authoring time no protected
environment, repository variable, signing secret, tag or release existed. This
change adds no user key steps: no key is generated, imported, stored or
configured here. The `sign-request-gate` and
`publication-gate` jobs therefore fail before any privileged job or environment
reference, so an accidental dispatch cannot look green. Do not set either
variable until the matching protection exists.

### Trusted source binding

The dispatch workflow YAML is read from `refs/heads/main`. A `trusted-source`
job runs before `plan`, `build` and `sign-request`, and `release-publish.yml`
re-checks its own dispatch. They require all of:

- `github.ref == refs/heads/main`, `workflow_dispatch`, `hatermedia/clipper`
  and a GitHub-hosted runner;
- the requested `source_commit` to be a full 40-character lowercase SHA;
- `source_commit == github.sha`, the exact commit the dispatch selected on
  `main`.

Every trusted checkout uses `${{ github.sha }}`, never the dispatched input or
an artifact-provided ref. A release commit therefore cannot substitute its own
validation, request, response or publication scripts for the reviewed `main`
scripts. The request, response and publication jobs each re-assert that their
plan's `source_commit` equals `GITHUB_SHA` before doing privileged work.
`release-publish.yml` additionally requires the response run's `head_sha`, the
original build run's `head_sha`, the provenance dispatch SHA and its own
dispatch SHA to be the same commit.

Third-party actions are pinned to immutable upstream commit SHAs (verified with
`git ls-remote` against their release tags) with the upstream version in a
comment. They are not floating major-version refs. See the pins in
`release-future.yml` and `release-sign-response.yml`.

These checks and repository variables are workflow **attestations**, not proof
that GitHub-side protection or environment isolation is configured. Protect
`main`, review these workflows as release-critical, and confirm the GitHub
settings themselves.

### Why a repository variable and not just `environment:`

An environment name is not a protection boundary. If a workflow references an
environment that does not exist, GitHub may auto-create it without protection
rules. The admin-controlled repository variable is an explicit provisioning gate
that fails the run before the environment is referenced, preventing an accidental
dispatch from auto-creating and using an unprotected environment. The workflow
cannot verify protection rules with its token, so the variable is an operator
attestation, not cryptographic proof. Protect `main` and review changes to
these workflows and scripts as release-critical.

## Dispatch: build and request only

Run `release-future` from `main` with:

- `source_commit`: the exact full 40-character commit the dispatch selected on
  `main` (`github.sha`). It must equal that dispatch commit; an older ancestor,
  a branch name, or any other ref is rejected before checkout.
- `version` and `release_tag`: exact `MAJOR.MINOR.PATCH` / `vMAJOR.MINOR.PATCH`.
- `mode`: `full-only` or `compact`.
- For `compact`, also the exact published base: `base_version`,
  `base_release_tag`, and SHA-256 pins for the base
  `ClipperManifest-<base>.json`, `SHA256SUMS-<base>.txt`, `.sig`, and
  `clipper-<base>-windows-x64-native.zip`.

For `full-only`, every base field must be empty. The plan step rejects mixed
input before any build work.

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
6. In the protected `clipper-release-sign-request` environment, writes the small
   request artifact `clipper-sign-request-<run_id>-1` containing exactly
   `request.json`, the exact versioned checksum bytes and one GitHub
   `attestations` bundle. It attests `request.json`, reports the request ID as
   the SHA-256 of its raw bytes, and never signs.

## Sign and response approval

The approved outbound local signer verifies that request and produces one
detached signature. Then dispatch `release-sign-response` from `main` with the
exact original `build_run_id`, the `request_sha256` request ID and the
`signature_hex` returned by the local signer. This is a **separate response
approval**, not an automatic continuation of the build.

The read-only response run proves the original run is the first, completed,
successful `release-future` dispatch from `main` at exactly its dispatch commit;
downloads the exact request and unsigned artifacts by run and name; verifies the
request archive zip digest; re-verifies the request attestation with
`gh attestation verify` and proves the signing certificate's deployment
environment is `clipper-release-sign-request`; reads the protected environment's
required-reviewer, no-self-review, no-admin-bypass and exact `main` branch-policy
rules; selects the single approval deployment for that environment at the
original build SHA and proves exactly one successful status URL is the original
run/job; imports only the signature bytes with
`import-checksum-signature.ps1`; and re-runs the reviewed static and packaged QA
harnesses with no runner key.

`gh` is used only for read-only verification and metadata here, and for release
operations later. No GitHub CLI command, hosted runner or cloud service signs
anything: only the approved outbound local signer signs, and it has no broker
permissions and never writes to GitHub.

It uploads:

- `clipper-<version>-<mode>-signed` — the exact signed release bundle and
  evidence;
- `clipper-<version>-<mode>-qa` — the signed static QA report;
- `clipper-<version>-<mode>-qa-packaged` — the strict packaged QA report;
- `clipper-release-plan` — the immutable plan for the publisher;
- `clipper-sign-response-<build_run_id>-1` — `response-provenance.json` plus
  the request, unsigned, request-archive, attestation, deployment and protected
  environment evidence.

`response-provenance.json` is the only trust record the publisher accepts. Its
`status` must be exactly `verified`; `partial` and `not_verified` block
publication. The response derives `verified` only when every entry in its exact
`checks` map is a strict boolean `true`: gh tooling preflight, original run,
sign-request job, request artifact and SHA, request archive digest, attestation
signature and attestation certificate environment, deployment record and status,
environment protection, unsigned metadata/artifact, plan, build report,
checksums, source tree, signature import and checksum binding, and both QA
reports. Publication requires that map itself, not only the rewritten `status`.

The record also carries structured `attestation`, `environment_protection` and
`deployment` blocks with their evidence hashes, plus the exact original build
run and `sign_request_job_id`, request ID, response run/attempt/workflow
ref/dispatch SHA, unsigned identity, release digests, every signed output
digest/size and strict `passed` flags for both QA reports. `runtime_proof` is
recorded as `pending`; it is not a live protected-environment approval run and
publication never treats it as a pass.

## Dispatch: publication

Only after a successful `release-sign-response` run with all five artifacts:

Run `release-publish` from `main` with:

- `response_run_id`: the successful `release-sign-response` run;
- `build_run_id`: the original `release-future` run named by the request and
  provenance (a separate input, never inferred from the response run);
- `request_sha256`: the exact request.json raw-byte SHA-256;
- the same exact source commit, version, mode, tag and compact base pins.

The publish job:

1. Requires `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true` and the
   `clipper-release-publication` environment approval, with no signing key in
   the environment.
2. Requires the published response run to be `completed/success`, attempt 1,
   dispatch-triggered, named `release-sign-response`, from `main`, at exactly
   the same trusted dispatch SHA as the original build. It checks the run API,
   the `response` job API and the artifact API identities.
3. Downloads the exact artifacts by run and name, then re-verifies the
   provenance `status`, original build run and `sign_request_job_id`, request ID,
   response run/head, unsigned identity and `signed_outputs` byte-for-byte. It
   requires the exact `checks` map with every entry strict true, re-reads
   `attestation-verification.json`, `environment-protection.json`,
   `deployment-selection.json` and `deployment-proof.json`, binds their evidence
   hashes and structured provenance fields, and requires the verified
   `clipper-release-sign-request` certificate environment and approval
   deployment/status at the original build SHA. The exact
   `attestation-verification.json` shape must also carry the DER environment OID
   `1.3.6.1.4.1.57264.1.23`, the `certificate.rawBytes` source, the source
   repository URI and the subject alternative name. It also re-derives the
   request/checksum/plan/build/signing/manifest digests from the downloaded
   bytes; no field is optional-if-present, and `runtime_proof` must still be the
   honest `pending` value.
4. Requires the signed static and packaged QA reports to prove the same commit,
   version, mode, tag, installer, portable and manifest hashes, with `install`,
   `smoke_test`, `uninstall`, `payload_parity`, `launcher_parity`,
   `portable_parity` and `sentinels_preserved` all strict booleans true. Compact
   additionally requires the six compact runtime checks and every plan-pinned
   base digest, joins the base installer digest to `base-authenticate.json`, and
   binds the signed base manifest to the plan pin.
5. Requires the response workflow at the trusted source commit to declare
   exactly read-only permissions (`contents`, `actions`, `attestations`), with no
   write permission, signing key or secret fallback.
6. Re-runs the signature and publish gates on the publication runner.
7. Requires the remote tag to still resolve to the exact source commit and the
   release to not already exist. An existing tag/release, a different commit or
   a tampered asset is refused.
8. Creates a **draft**, re-downloads every asset and compares SHA-256, then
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

- Provision and review all protected environments and their required reviewers
  and `main` deployment-branch restriction, then set the two repository
  variables only after the protections exist. Confirm no signing secret is
  created anywhere; there is no secret fallback to validate.
- Confirm on GitHub that `main` is protected (reviews, no force push/delete) and
  that only intended operators may dispatch. These are external settings; the
  workflow gates are attestations, not proof.
- Confirm one approved outbound local signer run and one separate response
  approval end to end against a non-public future version. The local signer
  needs its isolated config and reviewed bridge hashes; none of that is
  provisioned or exercised by this repository change.
- Independently review the packaged QA harness, including the compact runtime
  proof, in a real hosted run against a disposable base/target pair. Confirm the
  forced-refusal hold is released before Setup, the launcher (not the harness)
  relaunches the prior app, exactly one signed full installer is fetched and
  started, and the final target app plus user sentinels are verified.
- Confirm the publication gate on a real response run: the publisher compares
  every plan-pinned base digest and joins the base installer digest to
  `base-authenticate.json`. It does not re-download the base checksum file, so
  that join is QA evidence rather than an independent hash.
- Confirm GitHub's run API exposes no workflow-permission grant, so publication
  proves read-only response permissions from the trusted checkout's workflow
  source and the provenance `verified` status, not from a runtime permission
  introspection.
- Re-run the full source suite and static workflow contract tests.
