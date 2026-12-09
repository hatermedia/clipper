# verify_signature.py - verify the public 0.9.10 checksums with the checkout's
# own 0.9.10 source (production key pinned there).
# Usage: python verify_signature.py <checksums> <sig> <repo_root>
import sys
from pathlib import Path

checksums, sig, repo_root = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(repo_root / "src"))

from clipper.update import verify_checksums_signature, UPDATE_PUBLIC_KEYS  # noqa: E402

data = checksums.read_bytes()
signature = sig.read_bytes()
ok = verify_checksums_signature(data, signature, tuple(UPDATE_PUBLIC_KEYS))
print(f"signature_ok={str(ok).lower()} pinned_keys={len(UPDATE_PUBLIC_KEYS)}")
raise SystemExit(0 if ok else 1)
