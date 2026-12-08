"""Entry point for the frozen stable launcher."""

from __future__ import annotations

import sys

from clipper.launcher_entry import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
