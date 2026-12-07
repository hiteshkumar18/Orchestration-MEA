#!/usr/bin/env python3
"""
A look at each well before the analysis starts it, then out of the way.

run_pipeline_driver.py starts every well as a bare ``python3
mea_analysis_routine.py <recording> --well wellNNN ...``, and the bench's
python3 shim (Watcher._python3_shim) sends exactly those commands through
here. Three cases are handled; everything else, and any error in here, runs
the command unchanged:

* Already analysed. With --skip-spikesorting a finished well's checkpoint
  stays at "preprocessing complete", so the pipeline does not know it is
  done. Queue the date again (after a stop, say) and it carries on from the
  saved recording in binary/ and analyses the well again; with --clean-up
  that folder is empty and it crashes instead ("local variable 'si_file'
  referenced before assignment"). "Analyse again" → "Finish the rest" wants
  the results it already has: the well is skipped and they are kept.
  ("Redo every well" adds --force-restart, below.)
* Nothing to carry on from. The same empty folder, but the well is not done
  for this run: it stopped before its results were written, or this run
  sorts spikes and the earlier one only detected them. It can only start
  again, so --force-restart is added for that well.
* Empty recording. A recording stopped right after it started holds no
  samples, and the pipeline fails on it with "[Errno 22] Invalid argument".
  Said plainly instead, and nothing is written.

Asking for work to be redone (force restart, resume from a stage, re-analyse
bursts, rerun analyzer) bypasses the first two; an empty recording is still
not started, as asking again cannot put samples in it. MEA_WELL_GATE=0 turns
all of it off.
Each case prints one "MEA-BENCH wellNNN: ..." line into the driver log, which
rundetail.py and Watcher.read_driver_verdict read.

Usage (from the shim): well_gate.py <interpreter> <script> <args...>
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional

MARK = "MEA-BENCH"
ROUTINE = "mea_analysis_routine.py"
REDO = ("--force-restart", "--resume-from", "--resume_from", "--reanalyze-bursts",
        "--rerun-analyzer")
# Saved recordings the pipeline can resume from (spikeinterface's markers).
LOADABLE = ("si_folder.json", "cached.json", "cached.pkl", "cached.pickle")
# A recording bigger than this has samples in it; only smaller ones are opened.
EMPTY_MAX_BYTES = 64 * 1024 ** 2


def _opt(args: list[str], name: str) -> Optional[str]:
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def well_dir(recording: str, well: str, output_dir: str) -> Optional[Path]:
    """The well's output folder, as MEAPipeline lays it out:
    <output>/<project>/<date>/<chip>/<assay>/<run>/<well>."""
    parts = str(Path(recording).resolve()).split(os.sep)
    if len(parts) <= 5:
        return None
    return Path(output_dir).joinpath(*parts[-6:-1], well)


def is_empty(recording: str, rec: str, well: str) -> Optional[int]:
    """The file's size when this well's recording holds no samples, else None."""
    size = os.path.getsize(recording)
    if not recording.endswith(".h5") or size > EMPTY_MAX_BYTES:
        return None
    import h5py
    with h5py.File(recording, "r") as f:
        groups = f.get(f"recordings/{rec}/{well}/groups")
        if groups is None:
            return None
        raws = [g["raw"] for g in groups.values() if "raw" in g]
        if raws and all(r.shape[-1] == 0 for r in raws):
            return size
    return None


def decide(args: list[str]) -> tuple[list[str], Optional[str], bool]:
    """(arguments to run with, line to print, whether to run at all)."""
    if not args or not args[0].endswith(ROUTINE) or len(args) < 2:
        return args, None, True
    if os.environ.get("MEA_WELL_GATE", "1") == "0":
        return args, None, True
    recording, well = args[1], _opt(args, "--well")
    rec = _opt(args, "--rec") or "rec0000"
    if well:
        size = is_empty(recording, rec, well)
        if size is not None:
            return args, (f"{MARK} {well}: empty recording — {Path(recording).parent.name} "
                          f"holds no samples ({size / 1024:.0f} KB file), so there is nothing "
                          "to analyse. It was probably stopped right after it started."), False
    out = _opt(args, "--output-dir")
    if (not well or not out or _opt(args, "--output-subdir-after-well")
            or any(a.split("=", 1)[0] in REDO for a in args)):
        return args, None, True

    d = well_dir(recording, well, out)
    if d is None:
        return args, None, True
    ckpts = sorted((d / "checkpoints").glob("*_checkpoint.json"))
    if not ckpts:
        return args, None, True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import checkpoints
    row = checkpoints._norm(json.loads(ckpts[0].read_text()), ckpts[0])
    binary = d / "binary"
    # The pipeline skips a finished sorted well itself.
    if row["stage"] >= checkpoints.FINAL_STAGE or row["stage"] < 2:
        return args, None, True
    if (row["status"] == "complete" and row["mode"] == "detection_only"
            and "--skip-spikesorting" in args):
        return args, (f"{MARK} {well}: already analysed in an earlier run "
                      f"({row['last_updated'] or 'date unknown'}); its results are kept"), False
    # Not finished: it carries on from a binary/ folder that holds the recording.
    if any((binary / n).is_file() for n in LOADABLE):
        return args, None, True
    if binary.is_dir():
        return args + ["--force-restart"], (
            f"{MARK} {well}: starting again from the beginning — the earlier run's "
            "working copy of this well was cleaned up, so it cannot carry on from there"), True
    return args, None, True


def main() -> None:
    interpreter, args = sys.argv[1], sys.argv[2:]
    try:
        args, say, run = decide(args)
    except Exception as exc:                                # noqa: BLE001
        say, run = f"{MARK} well check skipped ({type(exc).__name__}: {exc})", True
    if say:
        print(say, flush=True)
    if not run:
        sys.exit(0)
    os.execv(interpreter, [interpreter] + args)


if __name__ == "__main__":
    main()
