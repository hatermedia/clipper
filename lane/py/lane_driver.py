"""Installed-product driver for the 0.9.12 bridge / 0.9.13 compact QA lane.

This is the only place the lane imports product code. It imports the **exact
installed tree** (``<install>\\_internal``) with the same CPython 3.13 minor the
packaged build uses, records the module identity hash, and then calls the same
approved functions the desktop app calls after its consent boundary.

It never edits product files, never supplies a digest, never disables TLS
verification and never performs a GUI click. Modes print one JSON object; exit 0
means the mode-specific contract held, 2 means a product failure, 3 means a
harness/config refusal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def emit(payload: dict, code: int) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return code


def load_pins(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def import_installed(install_root: Path):
    """Import ``clipper`` from the exact installed ``_internal`` tree."""

    internal = install_root / "_internal"
    if not internal.is_dir():
        raise RuntimeError(f"installed _internal tree missing: {internal}")
    sys.path.insert(0, str(internal))
    import clipper  # noqa: F401
    import clipper.update as update  # noqa: WPS433
    import clipper.compact_offer as compact_offer  # noqa: WPS433

    module_file = Path(update.__file__).resolve()
    if internal.resolve() not in module_file.parents:
        raise RuntimeError(
            f"imported update.py from outside the installed tree: {module_file}"
        )
    compact_file = Path(compact_offer.__file__).resolve()
    if internal.resolve() not in compact_file.parents:
        raise RuntimeError(
            f"imported compact_offer.py from outside the installed tree: {compact_file}"
        )
    return update, compact_offer, module_file


def module_identity(update, compact_offer, module_file: Path, pins: dict) -> dict:
    key = str(pins["expected"]["public_key"]).lower()
    keys = tuple(str(item).lower() for item in update.UPDATE_PUBLIC_KEYS)
    compact_file = Path(compact_offer.__file__).resolve()
    return {
        "module_file": str(module_file),
        "module_sha256": sha256(module_file),
        "compact_offer_file": str(compact_file),
        "compact_offer_sha256": sha256(compact_file),
        "product_version": getattr(__import__("clipper"), "__version__", None),
        "update_version": getattr(update, "__version__", None),
        "compact_switched": bool(getattr(update, "COMPACT_UPDATES", False)),
        "pinned_key": key,
        "pinned_key_present": key in keys,
        "update_public_keys": list(update.UPDATE_PUBLIC_KEYS),
        "python_version": sys.version.split()[0],
        # The harness is a CPython process importing the exact installed package
        # files; it sets the two markers the frozen build already has so the
        # installed-app relaunch branch runs. These fields record that honestly.
        "frozen": bool(getattr(sys, "frozen", False)),
        "meipass": getattr(sys, "_MEIPASS", None),
    }


def mark_frozen(install_root: Path) -> None:
    """Only set the interpreter markers; no product file is changed.

    ``launch_installer`` disables relaunch for a source/pip process. The hosted
    lane is not the GUI process, so it sets the two markers the frozen build
    already has; the normal installed-app relaunch branch then runs unchanged.
    """

    sys.frozen = True  # type: ignore[attr-defined]
    sys._MEIPASS = str(install_root / "_internal")  # type: ignore[attr-defined]


def copy_helper(helper_path: Path, evidence: Path) -> dict:
    evidence.mkdir(parents=True, exist_ok=True)
    info = {"source": str(helper_path), "existed": helper_path.is_file()}
    if helper_path.is_file():
        target = evidence / helper_path.name
        shutil.copy2(helper_path, target)
        raw = target.read_bytes()
        info.update(
            {
                "copy": str(target),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "bom_utf8": raw.startswith(b"\xef\xbb\xbf"),
                "crlf": b"\r\n" in raw,
                "text": raw.decode("utf-8-sig", errors="replace"),
            }
        )
    return info


def read_text_tail(path: Path, limit: int = 200) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def strict_staged_projection(value, pins: dict):
    """Return the exact pinned stage identity, or ``(None, reason)``.

    The evidence file is the product's ``stage_for_runner`` projection. Its
    version, base version and signed-envelope digest must equal the frozen pins;
    there is deliberately no fallback to a default or pinned value when a field
    is missing, because that would record consent for an unproven stage.
    """

    if not isinstance(value, dict):
        return None, "staged projection missing"
    if "staged" in value:
        return None, "outer stage response must use its staged projection"
    expected_version = str(pins["stage_b"]["version"])
    expected_base = str(pins["stage_b"]["base_version"])
    expected_digest = str(pins["stage_b"]["envelope"]["sha256"]).strip().lower()
    version = str(value.get("version") or "").strip()
    base_version = str(value.get("base_version") or "").strip()
    digest = str(value.get("envelope_digest") or "").strip().lower()
    if version != expected_version:
        return None, f"staged version {version!r} is not pinned {expected_version!r}"
    if base_version != expected_base:
        return None, (
            f"staged base_version {base_version!r} is not pinned {expected_base!r}"
        )
    if digest != expected_digest:
        return None, (
            f"staged envelope_digest {digest!r} is not pinned {expected_digest!r}"
        )
    return {
        "version": version,
        "base_version": base_version,
        "envelope_digest": digest,
    }, ""


def mode_bridge_offer(update, compact_offer, module_file, args, pins) -> int:
    result: dict = {
        "ok": False,
        "mode": "bridge-offer",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
    }
    try:
        release = update.check_for_update()
        if release is None:
            result["error"] = "no newer release was offered"
            return emit(result, 2)
        blockers = compact_offer.describe_blockers(release)
        result.update(
            {
                "release": release.to_dict(),
                "has_installer": bool(release.has_installer),
                "has_compact_payload": bool(release.has_compact_payload),
                "compact_decision": blockers,
            }
        )
        destination = update.cached_installer_path(release)
        destination.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()
        installer = update.download_installer(release, destination=destination)
        elapsed = round(time.time() - started, 3)
        result["download"] = {
            "installer_path": str(installer),
            "installer_bytes": int(Path(installer).stat().st_size),
            "installer_sha256": sha256(Path(installer)),
            "elapsed_seconds": elapsed,
            "pinned_sha256": str(pins["stage_a"]["installer"]["sha256"]),
            "pinned_bytes": int(pins["stage_a"]["installer"]["bytes"]),
        }
        expected = {
            "has_installer": True,
            "has_compact_payload": False,
            "compact_reason": "no_assets",
            "bytes": int(pins["stage_a"]["installer"]["bytes"]),
            "sha256": str(pins["stage_a"]["installer"]["sha256"]),
        }
        actual = {
            "has_installer": bool(release.has_installer),
            "has_compact_payload": bool(release.has_compact_payload),
            "compact_reason": str(blockers.get("reason") or ""),
            "bytes": result["download"]["installer_bytes"],
            "sha256": result["download"]["installer_sha256"],
        }
        result["contract"] = {"expected": expected, "actual": actual}
        mark_frozen(Path(args.install_root))
        log_path = Path(os.environ.get("LOCALAPPDATA") or "") / "Clipper" / "update.log"
        offset = log_path.stat().st_size if log_path.exists() else 0
        helper = update.launch_installer(
            installer,
            relaunch=True,
            wait_pid=0,
            release=release,
            progress=True,
        )
        result["helper"] = copy_helper(Path(helper), Path(args.evidence))
        result["update_log_after_launch"] = read_text_tail(log_path)
        result["log_offset"] = offset
        result["ok"] = all(actual[key] == expected[key] for key in expected)
        return emit(result, 0 if result["ok"] else 2)
    except Exception as exc:  # noqa: BLE001 - report the exact product failure
        result["error"] = f"{type(exc).__name__}: {exc}"
        return emit(result, 2)


def _stage(update, compact_offer, args, pins, result: dict) -> int:
    release = update.check_for_update()
    if release is None:
        result["error"] = "no newer release was offered"
        return emit(result, 2)
    offer = compact_offer.build_offer(
        release,
        install_root=Path(args.install_root),
        transaction_root=Path(args.transaction_root),
    )
    blockers = compact_offer.describe_blockers(release)
    result["release"] = release.to_dict()
    result["offer"] = None if offer is None else {
        "version": offer.version,
        "base_version": offer.base_version,
        "download_bytes": offer.download_bytes,
        "eligible": offer.eligible,
        "reason": offer.reason,
    }
    result["blockers"] = blockers
    if offer is None or not offer.eligible:
        result["error"] = "compact offer is absent or ineligible"
        return emit(result, 2)
    archive, summary = compact_offer.download_offer(
        release, install_root=Path(args.install_root)
    )
    staged = compact_offer.stage_for_runner(
        release,
        archive,
        Path(args.transaction_root),
        install_root=Path(args.install_root),
    )
    result["archive"] = {
        "path": str(archive),
        "bytes": int(Path(archive).stat().st_size),
        "sha256": sha256(Path(archive)),
        "pinned_sha256": str(pins["stage_b"]["payload"]["sha256"]),
        "pinned_bytes": int(pins["stage_b"]["payload"]["bytes"]),
    }
    result["plan_summary"] = summary
    result["staged"] = staged
    result["contract"] = {
        "payload_bytes_ok": result["archive"]["bytes"] == int(pins["stage_b"]["payload"]["bytes"]),
        "payload_sha_ok": result["archive"]["sha256"] == str(pins["stage_b"]["payload"]["sha256"]),
        "complete": bool(staged.get("complete")),
        "verified_files": int(staged.get("verified_files") or 0),
    }
    result["ok"] = all(
        [
            result["contract"]["payload_bytes_ok"],
            result["contract"]["payload_sha_ok"],
            result["contract"]["complete"],
            result["contract"]["verified_files"] > 0,
        ]
    )
    return emit(result, 0 if result["ok"] else 2)


def mode_compact_stage(update, compact_offer, module_file, args, pins) -> int:
    result: dict = {
        "ok": False,
        "mode": "compact-stage",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
    }
    try:
        return _stage(update, compact_offer, args, pins, result)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return emit(result, 2)


def mode_compact_consent(update, compact_offer, module_file, args, pins) -> int:
    """Record the app's consent record at the same boundary, without a click.

    The input must be the product's pinned ``stage_for_runner`` projection; an
    outer driver response or a missing identity field is refused rather than
    defaulted.
    """

    result: dict = {
        "ok": False,
        "mode": "compact-consent",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
    }
    try:
        staged = read_json(Path(args.staged_json))
        projection, problem = strict_staged_projection(staged, pins)
        if projection is None:
            result["error"] = problem
            return emit(result, 2)
        attempt_id = str(args.attempt_id).strip().lower()
        path = compact_offer.record_fallback_attempt(
            attempt_id=attempt_id,
            version=projection["version"],
            base_version=projection["base_version"],
            tag=str(args.tag),
            envelope_digest=projection["envelope_digest"],
            install_root=Path(args.install_root),
            transaction_root=Path(args.transaction_root),
        )
        result["attempt_id"] = attempt_id
        result["record"] = str(path) if path else None
        result["ok"] = path is not None
        return emit(result, 0 if result["ok"] else 2)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return emit(result, 2)


def mode_compact_decision(update, compact_offer, module_file, args, pins) -> int:
    """Read-only machinery proof: decision + authenticated base parity.

    It intentionally does not consume the consent record. The GUI path owns the
    single consume; this mode proves what that path will decide.
    """

    result: dict = {
        "ok": False,
        "mode": "compact-decision",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
    }
    try:
        outcome = compact_offer.latest_apply_outcome(Path(args.transaction_root))
        correlation = compact_offer.outcome_correlation(outcome or {})
        attempt = compact_offer.find_fallback_attempt(
            str(args.attempt_id).strip().lower(), Path(args.transaction_root)
        )
        installer_name = ""
        release = None
        try:
            release = update.fetch_release_by_tag(str((attempt or {}).get("tag") or ""))
            installer_name = update.installer_asset_name(
                release.installer_name, release.version
            )
        except Exception:  # noqa: BLE001 - the parity proof is still meaningful
            release = None
        proof, reason = compact_offer.prove_authenticated_base_parity(
            attempt, correlation, installer_name=installer_name
        )
        decision = compact_offer.fallback_decision(
            attempt,
            correlation,
            now=time.time(),
            installed_version=str(args.installed_version),
            install_root=Path(args.install_root),
        )
        result.update(
            {
                "release_tag": getattr(release, "tag", None),
                "installer_name": installer_name,
                "outcome": outcome,
                "correlation": correlation,
                "attempt": attempt,
                "decision": {"automatic": bool(decision.automatic), "reason": decision.reason},
                "parity": {
                    "ok": proof is not None,
                    "reason": reason,
                    "installer_sha256": getattr(proof, "installer_sha256", "") if proof else "",
                    "installed_version": str(args.installed_version),
                },
            }
        )
        result["ok"] = bool(decision.automatic) and proof is not None
        return emit(result, 0 if result["ok"] else 2)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return emit(result, 2)


def mode_fallback_headless(update, compact_offer, module_file, args, pins) -> int:
    """B3a only when no GUI desktop is available. Consumes the consent once."""

    result: dict = {
        "ok": False,
        "mode": "fallback-headless",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
    }
    try:
        outcome = compact_offer.latest_apply_outcome(Path(args.transaction_root))
        correlation = compact_offer.outcome_correlation(outcome or {})
        attempt = compact_offer.find_fallback_attempt(
            str(args.attempt_id).strip().lower(), Path(args.transaction_root)
        )
        decision = compact_offer.fallback_decision(
            attempt,
            correlation,
            now=time.time(),
            installed_version=str(args.installed_version),
            install_root=Path(args.install_root),
        )
        result["decision"] = {"automatic": bool(decision.automatic), "reason": decision.reason}
        if not decision.automatic:
            return emit(result, 2)
        if not compact_offer.consume_fallback_attempt(attempt, Path(args.transaction_root)):
            result["error"] = "the consent claim lost the atomic rename"
            return emit(result, 3)
        result["consumed"] = True
        release = update.fetch_release_by_tag(str(attempt["tag"]))
        try:
            installer_name = update.installer_asset_name(
                release.installer_name, release.version
            )
        except Exception as exc:  # noqa: BLE001
            result["error"] = f"installer name unusable: {exc}"
            return emit(result, 2)
        proof, reason = compact_offer.prove_authenticated_base_parity(
            attempt, correlation, installer_name=installer_name
        )
        result["parity_reason"] = reason
        if proof is None or not proof.installer_sha256:
            result["error"] = f"parity refused: {reason or 'installer digest missing'}"
            return emit(result, 2)
        installer = update.download_installer(
            release, destination=update.cached_installer_path(release)
        )
        result["installer"] = {
            "path": str(installer),
            "bytes": int(Path(installer).stat().st_size),
            "sha256": sha256(Path(installer)),
        }
        mark_frozen(Path(args.install_root))
        helper = update.launch_installer(
            installer,
            relaunch=True,
            wait_pid=0,
            release=release,
            progress=True,
            interlock=proof.as_interlock(),
        )
        result["helper"] = copy_helper(Path(helper), Path(args.evidence))
        result["ok"] = (
            result["installer"]["sha256"] == str(pins["stage_b"]["installer"]["sha256"])
            and result["installer"]["bytes"] == int(pins["stage_b"]["installer"]["bytes"])
        )
        return emit(result, 0 if result["ok"] else 2)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return emit(result, 2)


def mode_inspect(update, compact_offer, module_file, args, pins) -> int:
    transaction = Path(args.transaction_root)
    install = Path(args.install_root)
    result = {
        "ok": True,
        "mode": "inspect",
        "module_identity": module_identity(update, compact_offer, module_file, pins),
        "build_info_first_line": read_text_tail(install / "BUILD_INFO.txt", 1),
        "outcome": compact_offer.latest_apply_outcome(transaction),
        "outcomes": compact_offer.read_apply_outcomes(transaction),
        "attempt": read_json(transaction / "apply-attempt.json"),
        "journal": read_json(transaction / "activation.json"),
        "setup_marker": (transaction / "setup-interlock.json").exists(),
        "setup_claim": (transaction / "setup-claim.txt").exists(),
        "staged_present": (transaction / "staged").is_dir(),
        "update_log_tail": read_text_tail(
            Path(os.environ.get("LOCALAPPDATA") or "") / "Clipper" / "update.log"
        ),
    }
    return emit(result, 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pins", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--transaction-root", required=True)
    parser.add_argument("--evidence", default="")
    parser.add_argument("--staged-json", default="")
    parser.add_argument("--attempt-id", default="")
    parser.add_argument("--tag", default="")
    parser.add_argument("--installed-version", default="")
    parser.add_argument(
        "--mode",
        required=True,
        choices=(
            "bridge-offer",
            "compact-stage",
            "compact-consent",
            "compact-decision",
            "fallback-headless",
            "inspect",
        ),
    )
    args = parser.parse_args(argv)
    install_root = Path(args.install_root)
    try:
        update, compact_offer, module_file = import_installed(install_root)
    except Exception as exc:  # noqa: BLE001
        return emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 3)
    pins = load_pins(Path(args.pins))
    modes = {
        "bridge-offer": mode_bridge_offer,
        "compact-stage": mode_compact_stage,
        "compact-consent": mode_compact_consent,
        "compact-decision": mode_compact_decision,
        "fallback-headless": mode_fallback_headless,
        "inspect": mode_inspect,
    }
    return modes[args.mode](update, compact_offer, module_file, args, pins)


if __name__ == "__main__":
    raise SystemExit(main())
