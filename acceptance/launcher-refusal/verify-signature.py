# Verify the detached Ed25519 signature over SHA256SUMS-0.9.10.txt using the
# checkout's own pure-stdlib implementation and its pinned public keys.
# Usage: python verify-signature.py <checksums> <sig> <repo_root>
import sys
from pathlib import Path

checksums_path, sig_path, repo_root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(repo_root / "src"))

from clipper.update import verify_checksums_signature, UPDATE_PUBLIC_KEYS  # noqa: E402

data = checksums_path.read_bytes()
sig = sig_path.read_bytes()
ok = verify_checksums_signature(data, sig, tuple(UPDATE_PUBLIC_KEYS))
print(f"signature_ok={ok} pinned_keys={len(UPDATE_PUBLIC_KEYS)} keys={','.join(UPDATE_PUBLIC_KEYS)}")
raise SystemExit(0 if ok else 1)
