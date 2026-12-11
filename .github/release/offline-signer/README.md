# Clipper offline signing request verifier (local, read-only)

Status: **verification-only. Prepared and synthetically tested; never run
against a real request, real key, real release, or real GitHub run.**

This directory implements a **single-maintainer** policy: one explicit local
approval command authorizes exactly one version+commit, with no second reviewer.
The maintainer login and a per-request dispatch nonce replace the former
reviewer set. The approval is still independent local data, not a request claim.

This directory is data-only local tooling for the operator's signing machine.
It is not executed by any hosted workflow, it has no inbound listener, and it
never mutates GitHub: no upload, no dispatch, no comment, no tag/release write,
no PAT or secret creation, no schedule, no activation. It never imports,
extracts to a runtime path, or executes artifact content. The only outbound
calls are deterministic GETs through `gh api` and the official
`gh attestation verify` command.

## Files

| File | Purpose |
| --- | --- |
| `signer_contract.py` | Pure request/approval/checksum/zip validation and the deterministic decision. No network, no process, no filesystem writes. |
| `verify.py` | Read-only collector (`gh api` GETs + `gh attestation verify`) and CLI that writes one local verification report. |
| `handoff.py` | Pinned one-shot plan for the existing memory-only bridge. Writes create-exclusive journal/outbox records; does not import or execute the bridge. |
| `sign_approved.py` | Explicit one-shot `sign-approved` runner: re-verifies, binds stored bytes, reserves single-use markers, signs only through the pinned bridge, verifies the 129-byte signature, and publishes to the local outbox. |
| `request.schema.json` | Exact flat `schema=1` producer contract. Extra or missing keys are refused. |
| `signer-config.schema.json` | Isolated local config: absolute reviewed runtime paths and the pinned bridge/`dpapi.py`/checkout identities. |

## Trust chain

The request is a claim. It is accepted only when every claim is independently
reproduced:

1. **Local root pin (single maintainer).** A local approval record (`schema=1`,
   `kind=clipper-sign-request-approval`, `decision=approve`) supplies the exact
   GitHub `main` commit, version, run id and attempt, release tag, public key,
   the fixed review environment name, the single `maintainer_login` and the
   `dispatch_nonce`, the exact request ID, checksums SHA-256, unsigned artifact
   id/digest, and the **exact SHA-256 of the reviewed producer workflow file**
   at that commit. This record is the one-shot authorization: one explicit local
   command approves exactly one version+commit, and no second reviewer exists.
   The producer path itself is fixed to `.github/workflows/release-future.yml`
   and the environment to `clipper-release-sign-request`, so no approval can
   redirect verification. The record must live outside the repository, and its
   exact bytes are hashed into the report. The CLI repeats the security-critical
   values; both copies must agree before any network call.
2. **GitHub source truth.** The pinned commit must be the current
   `repos/hatermedia/clipper/commits/main` tip. The release process deliberately
   freezes `main` between build and import for this first rollout; a moved tip is
   a refusal, not an ancestry check. At that commit the workflow file hash,
   `src/clipper/__init__.py` version, `pyproject.toml` version, release notes,
   and the single `UPDATE_PUBLIC_KEYS` entry must match the pins.
3. **Real single-maintainer run.** The run is a completed, successful
   `workflow_dispatch` on `refs/heads/main`, attempt 1, with no prior attempt,
   the exact head SHA and workflow path. Both `actor.login` and
   `triggering_actor.login` must equal the approved `maintainer_login`, and the
   run's `display_title` must be exactly
   `Clipper release request <dispatch_nonce>` with a 32-character lowercase hex
   nonce. No job failed or was cancelled.
4. **Single-maintainer deployment environment.** The jobs API has no environment
   field, so the proof is a real deployment record: environment name, approved
   SHA, and the deployment ref. GitHub returns the literal branch `main` for
   environment deployments (verified live); the fully qualified
   `refs/heads/main` is also accepted. Tags and any other branch/ref are
   refused. A successful deployment status must carry the exact run URL or
   exact run/job URL (`log_url` or `target_url`); a job URL additionally
   requires that job to be completed/successful. Protection is then read from
   the environment record: `can_admins_bypass: false`, an exact custom branch
   policy containing only `main` (protected-branches mode is refused), and
   **no** `required_reviewers` rule, because the single maintainer is the only
   approver. The live API also returns one implicit `branch_policy` protection
   rule for that custom policy; at most one such marker is tolerated, and only
   because the custom policy and the exact `main` branch list are independently
   read and verified (a marker without them, or a duplicate, is refused). A zero
   `wait_timer` is tolerated; any other or malformed protection rule type is
   refused as unknown/unsafe, and the observed rule types plus the observed
   required-reviewer and branch-policy-marker counts are reported even on
   refusal. Independently,
   the single cryptographically verified result matching the exact
   `request.json` digest must carry the DER leaf certificate at
   `attestation.bundle.verificationMaterial.certificate.rawBytes`; the broker
   decodes standard base64 and strictly parses DER to read Fulcio OID
   `1.3.6.1.4.1.57264.1.23`. The human summary is never used, and there is no
   fallback or caller-supplied certificate. The attestation's own source ref
   remains exactly `refs/heads/main`. Unknown or absent fields fail closed; no
   field is inferred from a job or the request.
5. **Immutable artifact.** The request artifact is listed by the pinned name
   `clipper-sign-request-<run_id>-<run_attempt>`, belongs to the pinned run and
   head SHA, is not expired, and its size and API zip digest equal the bytes
   actually read. The unsigned build artifact id/digest must match the request,
   belong to the pinned source commit, and must not be expired or empty.
6. **Attestation.** The carried `request.attestation.jsonl` bundle is verified
   with `gh attestation verify --bundle` against the exact `request.json`
   bytes, pinned to the repository, signer workflow, source digest, signer
   digest, `refs/heads/main`, and GitHub-hosted runners. The verified statement
   subject digest must equal the request ID (`SHA256(request.json)`), the
   predicate source commit must equal the approved commit, and the carried
   bundle SHA-256 must equal the bytes that were verified. Absence or failure is
   a refusal.
7. **Exact checksum bytes.** The zip must contain exactly three files:
   `request.json`, `SHA256SUMS-<version>.txt`, and exactly
   `request.attestation.jsonl`. No directories, duplicates, absolute paths,
   `..` segments, or extra entries. The sums file's name, byte size and SHA-256
   must equal the request, and the bytes are the bytes that get signed later.
8. **Release state.** The version must be strictly newer than the latest
   GitHub release, and neither the tag nor a release for that tag may exist.

The request ID is `SHA256(request.json raw bytes)`, never a field the request
can choose. The decision report is deterministic: the same inputs produce
byte-identical JSON. It records only public metadata and check codes, never key
material.

## Producer contract

The producer publishes exactly one artifact named
`clipper-sign-request-<run_id>-<run_attempt>` containing:

- `request.json`: the flat schema in `request.schema.json`;
- `SHA256SUMS-<version>.txt`: the exact versioned checksum bytes to be signed
  (`<lowercase sha256>␠␠<name>` lines, no self-reference, installer entry
  required);
- `request.attestation.jsonl`: the GitHub attestation bundle whose subject is
  the exact `request.json` bytes.

The producer (`release-future.yml` → `sign-request` job) runs from `main` via
`workflow_dispatch` on a GitHub-hosted Windows runner in the protected
`clipper-release-sign-request` environment, attests only `request.json` with
`actions/attest-build-provenance`, and uploads only those three small data
files. Its request run is the run ID the operator pins. The separate
orchestrator performs the existing `gh workflow run` dispatch (with the run
title `Clipper release request <dispatch_nonce>`), so the original run's
`actor`/`triggering_actor` are the maintainer; this broker never dispatches, and
uses no token beyond read-only GETs.

## Operator usage

```powershell
python .github\release\offline-signer\verify.py `
  --approval  C:\secure\clipper\approval-0.9.14.json `
  --repo-root C:\src\clipper `
  --out       C:\secure\clipper\verify-0.9.14.json `
  --source-commit <40-hex-main-commit> `
  --version 0.9.14 `
  --run-id <numeric-run-id> `
  --run-attempt 1 `
  --workflow-path .github/workflows/release-future.yml `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b `
  --environment clipper-release-sign-request
```

Exit `0` means verified, `2` means a deterministic refusal (the report is still
written when the refusal happened after collection), `3` means GitHub data or
local IO could not be read. The report is created exclusively and never
overwritten.

Approval record example (stored outside the repository, from local secure data,
not from GitHub). One explicit local approval command writes this record and
covers exactly one version+commit; there is no second reviewer:

```json
{
  "schema": 1,
  "kind": "clipper-sign-request-approval",
  "decision": "approve",
  "repository": "hatermedia/clipper",
  "source_commit": "<40-hex>",
  "workflow_path": ".github/workflows/release-future.yml",
  "workflow_sha256": "<64-hex of the workflow file bytes at source_commit>",
  "run_id": 123456789,
  "run_attempt": 1,
  "version": "0.9.14",
  "mode": "full-only",
  "release_tag": "v0.9.14",
  "public_key": "6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b",
  "environment_name": "clipper-release-sign-request",
  "maintainer_login": "<approved-maintainer-login>",
  "dispatch_nonce": "<32-hex nonce used for the exact run title>",
  "request_id": "<64-hex SHA-256 of the exact request.json>",
  "checksums_sha256": "<64-hex SHA-256 of the exact versioned sums>",
  "unsigned_artifact_id": 123456789,
  "unsigned_artifact_digest": "<64-hex>",
  "approved_by": "<operator>",
  "approved_at_utc": "2026-12-11T18:00:00Z"
}
```

## Current live state: fail closed

Verification is expected to reject a live request until the single-maintainer
settings exist, and that is correct:

- the protected `clipper-release-sign-request` environment (custom `main`-only
  deployment policy, admin bypass disabled, no required-reviewer rule) must
  exist before a real producer run can produce the required deployment proof;
- the orchestrator must dispatch one exact run with the approved run title, and
  that run's actor/triggering actor must be the approved maintainer;
- no producer run/attestation has been approved by the maintainer yet.

Add the protected single-maintainer environment with those exact settings,
merge the reviewed producer path, and approve one exact run (version, commit,
request ID, checksums, unsigned artifact, and dispatch nonce) before expecting a
live pass. The verifier is not a substitute for those repository settings.

## Optional handoff (not executed here)

After a verified report, `handoff.py` can plan the use of the existing external
memory-only DPAPI bridge. It re-checks the report SHA-256, approval SHA-256,
report/approval pins, clean checkout at the pinned commit, exact checksum bytes,
and a pinned bridge file SHA-256. It then creates, create-exclusively:

- `journal/<request_id>.json`: one use per request ID; a second call refuses;
- `outbox/<version>-<request_id>.json`: the exact bridge argument list with an
  `<operator-supplied-currentuser-dpapi-blob>` placeholder.

It never reads a key, imports the bridge, or executes it. Executing the
outboxed command with the real protected blob remains a separate, explicit
operator action outside this phase. No key export, no store, no new PAT.

```powershell
python .github\release\offline-signer\handoff.py `
  --approval <approval.json> `
  --verification <verify-report.json> `
  --verification-sha256 <64-hex of that report> `
  --repo-root C:\src\clipper `
  --checksums <extracted>\SHA256SUMS-0.9.14.txt `
  --bridge C:\secure\bridge\bridge.py `
  --bridge-sha256 <64-hex of the reviewed bridge file> `
  --journal-dir C:\secure\clipper\journal `
  --outbox-dir  C:\secure\clipper\outbox `
  --authorize-signing-handoff
```

## Explicit one-shot `sign-approved` runner (not activated)

`sign_approved.py` is the only local path that may cause the reviewed
memory-only bridge to sign. It is manual, unscheduled, and not reachable from
any workflow. Its ordering is deliberate:

1. Loads an isolated local config (`signer-config.schema.json`) containing only
   absolute paths and reviewed pins: python/git runtime with SHA-256 pins, the
   bridge (`960b878d…705d`) and its sibling `dpapi.py` (`a204dce2…f6485`, the
   only module that unprotects), the clean signing checkout
   `309de5d655b2f286d57aca9c5f71a85a5069f78b`, the public key, the opaque DPAPI
   blob **path** (never opened, hashed, copied, or parsed here), and the private
   temp/journal/outbox directories. Reparse points anywhere on those paths,
   relative paths, overlapping directories, or a config inside the repository
   are refused.
2. Re-runs the complete read-only GitHub verification at that moment (source,
   run, jobs, protected environment, artifact digest, attestation, version/tag
   state) using the same approval record and explicit pins as `verify.py`.
3. Independently binds the operator-carried request zip to the freshly fetched
   artifact (full zip bytes, request bytes, checksum bytes, and bundle bytes)
   plus the request ID, version, checksums SHA-256/size, source commit, run, and
   approval pins.
4. Reserves create-exclusive `version`, `request-<id>`, and `sums-<sha>`
   markers **before any key use**. An existing marker refuses immediately; a
   crash after reservation leaves the request burned.
5. Materializes the exact public checksum bytes in a fresh private temp
   directory, re-hashes them, and asserts no `.sig` exists.
6. Invokes exactly one fixed bridge command (no shell, no generic command
   argument): the pinned python, the pinned bridge, the pinned credential path,
   the pinned clean checkout, the pinned public key, `--final-frozen`, with a
   scrubbed environment and private temp. The credential is never copied,
   parsed, unprotected, or logged by this runner.
7. Validates the bridge's public JSON against the pins, then verifies the
   canonical 129-byte signature (`128 lowercase hex + LF`) with the pinned
   checkout's independent `packaging/sign_release.py verify`, re-hashes the
   checksums, and binds the exact signature SHA/version.
8. Publishes `SHA256SUMS-<version>.txt`, its `.sig`, and a hash-only result
   record to the local outbox create-exclusively; the result file is written
   last as the completion marker. Reports contain no key, blob, client, or
   filesystem paths.

### Two checkouts (do not conflate)

- `--repo-root`: the read-only verification checkout used only to reason about
  the approval file and GitHub evidence.
- `checkout.path` in the isolated config: the original clean **signing**
  checkout pinned to `309de5d655b2f286d57aca9c5f71a85a5069f78b`. The bridge and
  the independent verifier run against this checkout only.

The runner refuses overlapping roots, and reports the pinned signing commit,
never a filesystem path.

```powershell
python .github\release\offline-signer\sign_approved.py `
  --config C:\secure\clipper\signer-config.json `
  --repo-root C:\src\clipper `
  --approval C:\secure\clipper\approval-0.9.14.json `
  --request-zip C:\secure\clipper\carried\clipper-sign-request-1234-1.zip `
  --request-id <64-hex SHA-256 of request.json> `
  --checksums-sha256 <64-hex SHA-256 of SHA256SUMS-0.9.14.txt> `
  --source-commit <40-hex> --version 0.9.14 --run-id <id> --run-attempt 1 `
  --workflow-path .github/workflows/release-future.yml `
  --public-key 6af383ab1bd307ff601f9572498a5e3ef93de929e59de1c5c921e8ffa306717b `
  --environment clipper-release-sign-request `
  --confirm-one-shot
```

Exit codes: `0` signed and published, `2` deterministic refusal, `3`
verification/IO unavailable, `4` unexpected internal failure. No write
credential, upload, dispatch, response, or scheduled task is involved.

### Settings that remain required before a real run

- Protected `clipper-release-sign-request` environment with admin bypass
  disabled, no `required_reviewers` rule (single-maintainer policy), and an exact
  custom deployment policy containing only `main`; the API's one implicit
  `branch_policy` rule and a zero wait timer are the only other rules tolerated,
  and unknown rule types, duplicates, or a marker without the verified custom
  policy are refused. The repository variable gate is set only after that. The
  environment record must expose these fields or verification fails closed.
- The maintainer's explicit local approval command for exactly one version,
  commit, request ID, checksums, unsigned artifact pins, and dispatch nonce. The
  approval replaces the reviewer set; no second reviewer is required. The
  orchestrator must dispatch only that exact run from `main`, with the approved
  run title, as the approved maintainer.
- A separately created isolated config on the signing machine with the reviewed
  bridge and `dpapi.py` hashes, absolute runtime paths, and secure ACLs on
  temp/journal/outbox. The blob path is recorded only by location, never by
  content.
- The original clean signing checkout at `309de5d…f78b` present, with the
  pinned public key in its `UPDATE_PUBLIC_KEYS`. This is distinct from
  `--repo-root`, which is only the read-only verification checkout.
- An authenticated `gh` session for read-only verification (including
  deployments and environment protection records; a token that cannot read them
  fails closed). On this public repository the three metadata APIs (environment,
  branch policy, deployment/status) were confirmed readable anonymously; no
  permission expansion is required or requested. The broker never dispatches
  and needs no write token.

## Deliberate limits

- Shape-only where the product already owns the authority: checksum sets are
  parsed strictly and must name the installer, but the full per-mode artifact
  set is still validated by the product's own release verifier before
  publication.
- The verifier proves provenance and byte identity, not that the build is
  correct or that the release is approved for publication.
- The deployment-environment proof reads only the verified result's
  `attestation.bundle.verificationMaterial.certificate.rawBytes` DER leaf. A
  bundle that only exposes `x509CertificateChain`, unpadded/URL-safe base64, or
  a non-UTF8String extension encoding is refused (compatibility unknown, never
  guessed). The human summary `verificationResult.signature.certificate` is
  not used.
- `gh attestation verify` requires a recent GitHub CLI with
  `--bundle/--source-digest/--source-ref/--deny-self-hosted-runners` (verified
  against 2.89.0).
- The environment health check needs a token that can read the environment's
  `protection_rules`. A permission failure exits `3` (cannot prove health); it
  is never treated as a pass.
- The single-maintainer proof checks the original run's dispatcher identity and
  run title; it does not replace GitHub account security, branch protection on
  `main`, or the maintainer's own key custody. No repository hardening changes,
  stale branch cleanup, or new policies are made here.
