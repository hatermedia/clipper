"""Score field_bench JSON on the public OpenArena clip. No video is distributed.

This checks whether a personal elimination banner was visible in the six
sampled panels, not whether a highlight is interesting or a cut is good.
See docs/AI_STACK_AUDIT.md for the recording, SHA-256, and limitations.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

SHA256 = "b5365144c0a4a3270877b1796ee980ce2ccbbec215c9450b642181bc9778f77c"

# One row per sheet, one-based panel -> name printed after "You fragged".
# A banner can span several panels and even two adjacent windows. "Fragged
# by" names the killer of the player, so those panels are intentionally absent.
SHEETS = (
    {3: "skelebot", 4: "skelebot"},
    {},
    {4: "skelebot", 5: "angelyss"},
    {},
    {6: "sorceress"},
    {1: "sorceress"},
    {3: "sorceress", 6: "sorceress"},
    {1: "sorceress", 2: "skelebot", 3: "skelebot"},
    {5: "sorceress", 6: "angelyss"},
    {1: "angelyss", 2: "angelyss", 5: "skelebot", 6: "skelebot"},
)


def grade(path: Path) -> dict:
    report = json.loads(path.read_text(encoding="utf-8-sig"))
    rows = [row for row in report["cases"] if row["file"] == 0]
    meta = report["summary"]
    if meta["window"] != 12 or meta["stride"] != 10 or len(rows) != len(SHEETS):
        raise ValueError("Use the default 12s windows, 10s stride, with OpenArena first")
    hits = misses = false_alarms = true_negatives = grounded = errors = 0
    for i, (row, labels) in enumerate(zip(rows, SHEETS)):
        if row["start"] != 10 * i or abs(row["end"] - min(10 * i + 12, 99.008)) > 0.02:
            raise ValueError("Different window schedule or clip length")
        if "error" in row:
            errors += 1
            continue
        detected = row["label"] in ("Elimination", "Multi-kill")
        if detected and labels:
            hits += 1
            reply = row["reply"]
            actor = labels.get(reply["frame"])
            quote = " ".join(reply["evidence"].lower().split())
            grounded += int(bool(actor) and f"you fragged {actor}" in quote)
        elif detected:
            false_alarms += 1
        elif labels:
            misses += 1
        else:
            true_negatives += 1
    return dict(model=meta["model"], backend=meta["backend"], hits=hits, misses=misses,
                false_alarms=false_alarms, true_negatives=true_negatives, panel_and_name=grounded,
                errors=errors)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("reports", type=Path, nargs="+")
    args = parser.parse_args()
    digest = hashlib.sha256()
    with args.video.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != SHA256:
        parser.error("This rubric is specific to the unmodified public recording")
    for path in args.reports:
        print(json.dumps(grade(path)))


if __name__ == "__main__":
    main()
