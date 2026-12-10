# Automatic-Setup interlock wire contract (frozen for QA)

This document restates the contract that must hold between

1. the **automatic full-installer helper** (PowerShell emitted by
   `src/clipper/update.py`), and
2. the **signed Setup** (`packaging/clipper.nsi`, block gated by
   `CLIPPER_SETUP_INTERLOCK`),

and the parts of it this harness proves. It was derived read-only from the
gated `.nsi` header/functions and from the checkpoint interlock section. It is
the coordination artifact: any change to the fields, order, or exit split below
must be routed through the manager before the fixture lane is re-baselined.

## 1. State root and lock

- `transaction_root` is a **compile-time per-user state folder** baked into
  Setup (`${TRANSACTION_ROOT}`). It is never a command-line value; the source
  contract test asserts `GetOptions "/CLIPPERROOT"` does not exist. A relative
  path, a UNC share and a reparse point are refused (`exit 6`).
- Lock file: `<transaction_root>\transaction.lock`.
- Owner semantics (already shipped in `update_activate.transaction_lock`):
  `open(..., "a+b")`; grow a zero-length file to one byte; lock byte 0 at
  offset 0, exclusive, non-blocking (`msvcrt.locking(LK_NBLCK, 1)`).
- Setup mirrors it exactly: `CreateFileW` share `0x3`, `OPEN_ALWAYS`,
  `SetFilePointer` end, write one byte when empty, `LockFileEx(0x3)` one byte.
  `LockFile` is never used because it can wait.
- Interop invariant: an owner on either side must exclude the other **in both
  directions**, on the same byte, with no TTL and no PID probing. The OS drops
  the lock when a process dies.

## 2. Marker

`<transaction_root>\setup-interlock.json`

- Written by the helper **while it holds the transaction lock**, immediately
  before `Start-Process`, flushed to disk.
- The helper **never rewrites it after `Start-Process`**. Setup is the sole
  writer from the handoff: a post-handoff PID update could recreate a marker
  that a fast successful Setup had already quarantined (run 48628373834,
  `exit 96`).
- Presence is authoritative; contents are diagnostic only. A file, partial
  file, directory or link at that path blocks compact writes, recovery and
  ordinary launch with `SetupInterlockBlocked`.
- Only a **confirmed exact Setup exit** may clear it, and the clear must be
  safe (see exit map).
- Suggested record (current helper): `schema=1`,
  `kind="clipper-automatic-setup-interlock"`, `phase`, `installer`,
  `installer_sha256`, `target_version`, `base_version`, `envelope_sha256`,
  `install_root`, `transaction_root`, `started_at`.

## 3. Claim

`<transaction_root>\setup-claim.txt`

One value per line, exactly eight lines, in this order:

```text
clipper-setup-claim/1
<claim_id: exactly 32 characters>
<base_version: non-empty, e.g. 0.9.11>
<target_version: must equal Setup ${VERSION}>
<installer_sha256: exactly 64 lowercase hex>
<envelope_sha256: exactly 64 lowercase hex>
<install_root: exactly the installed folder, no trailing separator>
<transaction_root: exactly the state folder Setup locked, normalised>
```

Two encodings are accepted, detected from the first two bytes (a UTF-16LE
`c` is `0x63 0x00`), never guessed per line:

- **UTF-16LE without a BOM — primary.** The helper writes this. It is the only
  form that carries a non-ASCII install or state path exactly, because
  `FileReadUTF16LE` compares wide strings. Lines are CRLF-terminated.
- **ASCII — legacy/compat.** Accepted for printable-ASCII values only. The
  helper must refuse to use it for a non-ASCII path; the ANSI conversion is
  code-page dependent. Setup still compares the converted value with its own
  Unicode `$INSTDIR`/`$TxLockRoot`, so a mismatch refuses.

Anything else (a UTF-8 BOM, a UTF-16LE BOM, UTF-8 text, UTF-16BE) does not
match the magic line and is refused (`exit 7`), never decoded by trial. A
malformed, missing or mismatched claim is refused and never downgraded to the
manual route.

Setup's reader is `DetectTransactionClaimEncoding` + the `ClaimLine` macro;
every one of the eight fields goes through `ClaimLine`, so a plain `FileRead`
can never silently convert through the ANSI code page.

Setup reads the file with `FileRead` and refuses (`exit 7`) when the protocol
line, id length, target version, install root or transaction root does not
match, or when the marker/claim is missing, malformed, a directory or a link.
`installer_sha256` and `envelope_sha256` are length-checked only by Setup; the
helper is the side that verifies the bytes.

Claim mode is selected by `/CLIPPERCLAIM=<id>` on Setup's command line. A
present but malformed switch is still claim mode. Without the switch Setup is
on the manual route.

## 4. Helper sequence (target contract)

1. wait for the app to exit (unchanged);
2. acquire the byte lock on `transaction.lock`;
3. while holding it: marker and claim absent; `setup_interlock_protocol == 1`
   (from the authenticated compact envelope); `BUILD_INFO.txt` first line ==
   `Clipper <base_version>`; signed envelope present and SHA-256 matches;
   an activation journal is either absent or the exact terminal `rolled_back`
   record the app proved (prepared/swapped/verified/foreign journals refuse);
4. archive only that terminal journal into `quarantine`;
5. write the marker (UTF-8 no BOM, durable, flushed);
6. write the 8-line claim (UTF-16LE no BOM, durable, flushed);
7. **release the lock**;
8. `Start-Process Setup /S /CLIPPERCLAIM=<id>` (Setup resolves the install
   folder itself; the helper does not pass `/D`);
9. wait with a bounded timeout; read the exit code;
10. clear the marker+claim only for the proven pre-write refusals, while
    re-holding the lock and only when the claim id and marker identify this
    attempt; keep them otherwise.

Step 7 is mandatory: Setup re-takes the same byte lock and asserts the claim, so
holding it across `Start-Process` would refuse every automatic run with
`exit 6` before any write. The build gate `-SetupInterlock` is off by default
and requires this helper shape plus the signed-release marker
`ClipperSetupInterlockProtocol1` embedded in the installer's version resource.

## 5. Exit split

| Exit | Meaning | Helper action |
| --- | --- | --- |
| 0 | installed | marker/claim already quarantined by Setup; done |
| 2 | app still running, nothing written | clear, safe to relaunch |
| 3 | target folder foreign, nothing written | clear, safe to relaunch |
| 4 | launcher folder refused, nothing written | clear, safe to relaunch |
| 5 | late launcher refusal after payload | **keep**, paused |
| 6 | lock busy/unusable, nothing written | clear, safe to relaunch |
| 7 | claim/precondition refused, nothing written | clear, safe to relaunch |
| 8 | install done, record could not be quarantined | **keep**, paused |
| timeout / killed / unreadable exit | uncertain | **keep**, paused |

The fixture lane asserts the full exit map against the spec helper, and the
key generated-helper paths (exit 7 clear, exit 8 keep, exit 95 identity
refusal) against the production generator's output. Exit 4 counts as pre-write
only for a 0.9.11+ build whose late launcher refusal uses exit 5; otherwise it
is late and the records stay.

## 6. Quarantine (manual repair)

A manual Setup may repair an orphaned record only after `VerifyInstallComplete`
(exe, uninstaller, `BUILD_INFO.txt`, PyInstaller marker, registry version, and
the launcher trio when provisioned) and only while holding the lock. It renames
`activation.json`, then `setup-claim.txt`, then `setup-interlock.json` into
`<transaction_root>\quarantine` (unique names), never deleting them, marker
last. A claim-mode run treats a journal appearing late as residue (`exit 8`),
never as repair. Any doubt leaves every record in place.

## 7. What this harness proves

- exact byte-lock interop in both directions (Python owner ↔ Setup owner;
  also the PowerShell `FileStream.Lock` used by the helper);
- the claim matrix, including UTF-16LE primary, ASCII legacy compatibility, a
  Unicode install root, and UTF-8/UTF-16LE BOM or truncated/malformed claims
  refused, with byte-level proof that every refusal is pre-write;
- marker persistence across helper and Setup interruption;
- manual repair under lock, and refusal when the install is not verifiably
  complete;
- journal terminal `rolled_back` versus `unresolved`, with no unsafe clear;
- the legacy 0.9.11 manual route (no lock held, no claim, no marker);
- the generated `update.py` helper: UTF-16LE claim bytes, claim-id handshake,
  pre-write clear, late-exit keep, identity refusal and terminal-journal
  archiving, driven against the compiled fixture, including three repetitions
  of the very fast successful Setup/records-disappeared path with no
  post-handoff marker write.

It does **not** prove `launch_installer`'s signed-release gate
(`ReleaseInfo`/`_verified_digest`/Ed25519 envelope verification), a signed
packaged build, or a real install/activation. Those remain separate gates.
