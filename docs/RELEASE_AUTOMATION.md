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

The single-maintainer one-command local driver that performs the build, signing
and response steps is documented under
[One-command local release driver](#one-command-local-release-driver-single-maintainer).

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

1. **Protected request environment.** Create `clipper-release-sign-request` with a
   `main` deployment-branch restriction, no admin bypass and, under the
   single-maintainer policy, no required reviewers. Then set repository variable
   `CLIPPER_RELEASE_MAINTAINER` to the exact approved login. That variable is the
   workflow-side authorization gate: only that actor may dispatch the build,
   response and publication workflows. The environment needs no signing secret:
   the key never enters GitHub.
2. **Protected response approval.** The `release-sign-response` dispatch is a
   separate manual approval of one exact request/signature pair, made by the same
   reviewed maintainer variable. It runs read-only, needs no environment secret
   and has no broker permissions.
   **Do not store the signing key as a repository or organization secret**, and
   do not create a signing environment secret; there is nothing for it to hold.
3. **Protected publication environment.** Create `clipper-release-publication`
   with a `main` deployment-branch restriction (no required reviewers in
   single-maintainer mode). Then set repository variable
   `CLIPPER_PUBLICATION_ENVIRONMENT_READY=true`.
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
configured here. The `sign-request-gate` and `publication-gate` jobs therefore
fail before any privileged job or environment reference, so an accidental
dispatch cannot look green. Do not set `CLIPPER_RELEASE_MAINTAINER` or
`CLIPPER_PUBLICATION_ENVIRONMENT_READY` until the matching protection exists.

### Trusted source binding

The dispatch workflow YAML is read from `refs/heads/main`. A `trusted-source`
job runs before `plan`, `build` and `sign-request`, and `release-publish.yml`
re-checks its own dispatch. They require all of:

- `github.ref == refs/heads/main`, `workflow_dispatch`, `hatermedia/clipper`
  and a GitHub-hosted runner;
- the requested `source_commit` to be a full 40-character lowercase SHA;
- `source_commit == github.sha`, the exact commit the dispatch selected on
  `main`;
- `github.actor` and `github.triggering_actor` to both be the reviewed
  `CLIPPER_RELEASE_MAINTAINER`, and the build run title to be exactly
  `Clipper release request <dispatch_nonce>` with a 32-hex nonce.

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
rules. The admin-controlled `CLIPPER_RELEASE_MAINTAINER` variable names the one
approved dispatcher, and the workflow gates fail before any privileged job or
environment reference when it is missing or does not match the run actor. The
`CLIPPER_PUBLICATION_ENVIRONMENT_READY` variable is the matching provisioning
attestation for publication. The workflow cannot verify GitHub-side protection
rules with its token, so both variables are operator attestations, not
cryptographic proof. Protect `main` and review changes to these workflows and
scripts as release-critical.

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
single-maintainer protection rules (no required reviewers, no admin bypass and
an exact `main` branch policy, with a zero wait timer tolerated); selects the
single approval deployment for that environment at the
original build SHA and proves exactly one successful status URL is the original
run/job; imports only the signature bytes with
`import-checksum-signature.ps1`; and re-runs the reviewed static and packaged QA
harnesses with no runner key.

`gh` is used only for read-only verification and metadata here, and for release
operations later. No GitHub CLI command, hosted runner or cloud service signs
anything: only the approved outbound local signer signs, and it has no broker
permissions and never writes to GitHub.

It uploads:

- `clipper-<version>-<mode>-signed`: the exact signed release bundle and
  evidence;
- `clipper-<version>-<mode>-qa`: the signed static QA report;
- `clipper-<version>-<mode>-qa-packaged`: the strict packaged QA report;
- `clipper-release-plan`: the immutable plan for the publisher;
- `clipper-sign-response-<build_run_id>-1`: `response-provenance.json` plus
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

## One-command local release driver (single maintainer)

Status: **local operator entry, prepared and synthetically tested, never run
against real GitHub, a real key or a real release.** It is the single command
that carries one reviewed release from the unsigned hosted build, through the
existing approved outbound local signer, to the signed hosted QA response. It
does not replace any workflow, does not add a credential, and cannot publish.

`.github/release/start_release.py` is a local, non-scheduled, one-shot driver.
It reuses the existing `gh` login for read-only `gh api` GETs and for exactly
two dispatches:

```powershell
gh workflow run release-future.yml --ref main
gh workflow run release-sign-response.yml --ref main
```

There is no other `gh workflow run`, no publish dispatch, no write API call, no
tag, release, secret, environment, setting or push mutation, and no execution or
import of downloaded artifact content. No token, daemon or service is created.

### Exact invocation

With the manager-provisioned local profile in place, one release is three
explicit authorization inputs:

```powershell
python .\.github\release\start_release.py `
  --commit <40-hex reviewed main commit> `
  --version 0.9.14 `
  --mode full-only
```

The profile supplies only the established, reviewed constants: the release
public key, the maintainer login, both reviewed workflow blob hashes, the
isolated signer config path, the private run parent, and an optional pinned
interpreter. It cannot choose the commit, version, mode, compact base pins,
dispatch nonce or any timeout, and it is not a trust root: every value is
re-verified against GitHub, the repository source and the signing config.

The flag-only route remains valid and is the fallback when no profile exists:

```powershell
python .\.github\release\start_release.py `
  --commit <40-hex main commit> `
  --version 0.9.14 `
  --mode full-only `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b `
  --maintainer <reviewed maintainer login> `
  --producer-workflow-sha256 <reviewed release-future.yml blob SHA-256> `
  --response-workflow-sha256 <reviewed release-sign-response.yml blob SHA-256> `
  --work-dir D:\clipper-release `
  --signer-config D:\clipper-signer\signer-config.json
```

`--work-dir` (or the profile `run_parent`) is an existing local directory
outside the repository; the driver creates exactly one private
`release-<version>-<mode>-<nonce>` child inside it and refuses to reuse it.
`--signer-config` is the pre-existing approved isolated signing config; the
driver reads its declared paths and outbox location but never opens, hashes or
copies the key, the DPAPI blob or the bridge.

For `compact`, add `--base-version`, `--base-release-tag`,
`--base-manifest-sha256`, `--base-checksums-sha256`,
`--base-signature-sha256` and `--base-portable-sha256`. For `full-only`, every
base argument must be absent; the driver refuses a mixed input before any
GitHub call. A profile never supplies base pins: the compact proof stays an
explicit release authorization.

`--dispatch-nonce` is optional. When omitted the driver generates a fresh
32-hex nonce; pass the printed value to the producer and response `run-name`
conventions below. An existing run with the same nonce or the same response
identity is refused before dispatch, as is an already-signed version.

### Local profile

The default profile path is
`%LOCALAPPDATA%\ClipperReleaseSigning\single-maintainer\release-profile.json`.
It is loaded automatically only when `--profile` is omitted and that file
exists; `--profile <path>` selects another file and fails if it is missing, and
`--no-profile` ignores the default entirely. The driver never reads a profile
from inside the repository and never writes one.

| Key | Value |
| --- | --- |
| `schema`, `kind` | `1`, `clipper-release-profile` |
| `public_key` | exact reviewed 64-hex release public key |
| `maintainer` | exact reviewed maintainer login |
| `producer_workflow_sha256` | reviewed `release-future.yml` blob SHA-256 |
| `response_workflow_sha256` | reviewed `release-sign-response.yml` blob SHA-256 |
| `signer_config` | absolute isolated signer config path outside the repository |
| `run_parent` | absolute private run parent outside the repository |
| `runtime` (optional) | `{ "python": <absolute interpreter path>, "python_sha256": <64-hex> }` |

The profile is strict local JSON: exact key set (no extras), duplicate keys and
non-finite numbers refused, absolute paths only, 64 KiB cap, no reparse points,
and it must live outside the repository. A profile value and its CLI flag may
never coexist; supplying both fails closed with `profile_cli_conflict`. A
tampered profile fails closed before the build: the workflow hashes must equal
the blobs at the pinned commit, the public key must equal the single
`UPDATE_PUBLIC_KEYS` entry at that commit, the maintainer must equal both
`gh api user` and `CLIPPER_RELEASE_MAINTAINER`, and the optional interpreter
hash must match the file actually used to launch `sign_approved.py`.

The driver deliberately does not re-read environment protection rules. The
hosted response and the broker own that proof; GitHub's actual environment
metadata exposes it as `protection_rules: [{type: "branch_policy", id: ...}]`
with `deployment_branch_policy` custom main-only, no required reviewers and
`can_admins_bypass: false`. Adding a second local read would duplicate, and
could drift from, that verified proof.

### Read-only preflight

`--check` performs the same GitHub reads, pin checks and local shape checks and
then stops. It writes nothing, reads no key material, invokes no signer and
dispatches nothing:

```powershell
python .\.github\release\start_release.py --commit <commit> --version 0.9.14 --mode full-only --check
```

It fails closed when the `gh` actor is not the reviewed maintainer, the actor
lacks admin or maintain permission, the repository variable
`CLIPPER_RELEASE_MAINTAINER` is missing or names a different login, the pinned
commit is not the current `main` tip, the version is not newer than the latest
release, the tag or release already exists, either workflow blob hash differs
from its reviewed pin, the producer does not accept `dispatch_nonce`, the
source version files or `UPDATE_PUBLIC_KEYS` disagree, a profile value conflicts
with a CLI flag, the profile is malformed, or the run directory is not new.

### What the run does

1. Verifies the actor from `gh api user`, the repository maintain permission,
   the configured `CLIPPER_RELEASE_MAINTAINER` variable, the exact `main` tip,
   the two workflow blob hashes at that commit, the single source public key,
   the version and release absence, and that the local signing version was not
   already consumed (`version-<v>.reserve`, outbox sums, or a prior result).
   A local profile can only confirm those same reviewed constants.
2. Dispatches `release-future.yml --ref main` once, with `source_commit`,
   `version`, `mode`, `release_tag`, the compact base pins and the
   `dispatch_nonce`. The dispatch inputs are recorded first, so an ambiguous
   failure can never be retried blindly.
3. Waits within a bounded deadline for exactly one run whose `display_title` is
   `Clipper release request <dispatch_nonce>`, with `workflow_dispatch`, branch
   `main`, the pinned `head_sha`, path `release-future.yml`, actor and
   triggering actor equal to the maintainer, attempt 1 and no previous attempt.
   Zero, two or a rerun fails closed.
4. Waits for `completed/success`, then binds the immutable request artifact by
   exact name `clipper-sign-request-<run_id>-1`, ID, API digest, size, run and
   `head_sha`. It downloads the archive as data only and proves the embedded
   `request.json`, checksum bytes and pins against the source commit.
5. Writes `approval.json` outside the repository, binding the verified
   maintainer identity, the dispatch nonce and the request. It then invokes the
   existing local `sign_approved.py` once, which re-verifies everything against
   GitHub before any key use and signs only the exact checksum bytes.
6. Reads only the detached `.sig` (129 canonical bytes) and its local result
   record from the signer outbox. The signature file and checksum bytes are
   verified in place; they are never copied into the run directory, and the
   key, blob and bridge are never opened.
7. Re-checks that `main` still equals the pinned commit, then dispatches
   `release-sign-response.yml --ref main` once with exactly `build_run_id`,
   `request_sha256` and `signature_hex`.
8. Waits for the one run titled `Clipper release response <build_run_id>
   <request_sha256>` with the same event, branch, commit, path, attempt and
   no-previous-attempt identity, requires `completed/success`, and requires the
   four response artifacts (`-signed`, `-qa`, `-qa-packaged`,
   `clipper-sign-response-<build_run_id>-1`) to exist and match the run. It then
   reports signed hosted QA success.

Publication remains the separate manual `release-publish` step documented
above. The driver records `publish_dispatched: false` in its final
`release-run.json`.

### Workflow run-name contract

The driver matches `display_title` exactly, so the reviewed producer and
response workflows must set:

- `run-name: Clipper release request ${{ inputs.dispatch_nonce }}` on
  `release-future.yml`, with a required `dispatch_nonce` input;
- `run-name: Clipper release response ${{ inputs.build_run_id }} ${{ inputs.request_sha256 }}`
  on `release-sign-response.yml`.

A missing or different title fails closed as `run_discovery_timeout`; there is
no name-based fallback.

### Local approval record

The driver writes exactly these keys, sorted, outside the repository:

| Key | Value |
| --- | --- |
| `schema`, `kind`, `decision` | `1`, `clipper-sign-request-approval`, `approve` |
| `repository` | `hatermedia/clipper` |
| `source_commit` | exact reviewed `main` commit |
| `workflow_path`, `workflow_sha256` | fixed producer path and its reviewed blob hash |
| `run_id`, `run_attempt` | verified request run, always `1` |
| `version`, `mode`, `release_tag`, `public_key` | request pins |
| `environment_name` | `clipper-release-sign-request` |
| `maintainer_login` | actor verified from `gh api user` |
| `dispatch_nonce` | 32-hex nonce of the exact build dispatch |
| `request_id` | SHA-256 of the exact `request.json` bytes |
| `checksums_sha256` | SHA-256 of the exact versioned checksum bytes |
| `unsigned_artifact_id`, `unsigned_artifact_digest` | request unsigned identity |
| `approved_by`, `approved_at_utc` | maintainer login and UTC approval time |

This is the single-maintainer broker schema: `maintainer_login` and
`dispatch_nonce` replace the previous multi-reviewer `reviewer_logins` set. The
local signer's approval validation must accept exactly this key set and
nothing else; the driver refuses to emit a drifted record.

### Fail-closed behavior

The driver refuses, with no further dispatch, on: a changed `main` tip or
pinned commit, an old or already released version, an existing tag or release,
a nonce or response identity that already exists, an ambiguous or rerun run, a
failed build or response, a truncated run list, a request artifact whose
name/ID/digest/size/run/head disagree, any pin, schema or approval drift, an
already consumed signing version, a signer refusal or timeout, non-canonical
signature bytes, or any response artifact gap. Every write is
create-exclusive; a failure after the build dispatch leaves a `failure.json`
naming the stage, and the run directory is never silently reused. There is no
automatic retry, no unsigned fallback and no partial-state continuation.

### Provisioning that is still needed

- Provision the protected `clipper-release-sign-request` and
  `clipper-release-publication` environments, `main` protection,
  `CLIPPER_RELEASE_MAINTAINER` and `CLIPPER_PUBLICATION_ENVIRONMENT_READY`
  exactly as described above. The driver cannot verify or create those
  settings.
- Have the producer and response workflow changes reviewed and merged so the
  run-name and `dispatch_nonce` contract above holds, then pin their blob
  hashes for the release commit.
- Keep the local signer's approval validation on the single-maintainer schema
  fields above, and keep the existing isolated signer config, pinned bridge and
  reviewed checkout in place.
- Provision the local release profile from the exact review merge
  (`%LOCALAPPDATA%\ClipperReleaseSigning\single-maintainer\release-profile.json`):
  release public key, maintainer login, both reviewed workflow blob hashes,
  signer config path, private run parent and optional interpreter pin. The
  operator then runs only `--commit`, `--version` and `--mode`; there are no key
  steps for the user and the profile is never copied into the repository.
  Re-issue the profile whenever the reviewed producer or response workflow
  changes; an outdated hash fails closed before the build.
- Exercise one full non-public release end to end, including one real offline
  signing run and one signed hosted QA response, before treating the driver as
  release-ready. The synthetic suite covers every refusal path but not a live
  key, bridge or GitHub run.

Run the synthetic contracts with:

```powershell
python -m pytest tests/test_release_orchestrator.py -q
```

## Preserved existing paths

`release.yml` is untouched. Its tag-push build/publish and its guarded manual
recovery dispatch remain the current production route. `compact-assets-gate.yml`,
`docs/E2E_0.9.10.md`, and the offline custodian/key workflow remain the
authoritative historical/manual gates. This future pipeline is additional and
opt-in.

## Remaining validation before calling it release-ready

- Provision and review all protected environments and their single-maintainer
  protection rules (no required reviewers, no admin bypass, exact `main`
  deployment-branch restriction), then set `CLIPPER_RELEASE_MAINTAINER` and
  `CLIPPER_PUBLICATION_ENVIRONMENT_READY` only after the protections exist.
  Confirm no signing secret is created anywhere; there is no secret fallback to
  validate.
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
