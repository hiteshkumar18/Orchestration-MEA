"""Spike sorting with a chosen sorter as a lane: one cluster job per well.

The standard analysis follows Settings (today: spike detection only). These
lanes are for dates someone asks to have sorted, with Kilosort, with Lupin, or
with both to compare. Everything except finding the neurons is MEA-Analysis's
own step, untouched: cleaning, measurements, quality check, bursts, pictures.
A job (sort_well.py, on the computer's own MEA-Analysis) does one well:

  1. the recording is copied from the NAS to the computer's fast disk and
     cleaned;
  2. Kilosort (graphics card) or Lupin (processor, from the software folder
     every cluster computer shares, cfg.lupin_root) finds the neurons;
  3. each neuron is measured;
  4. the quality check, the bursts and the pictures.

The results go to <sorting results>/<Kilosort|Lupin>/<project>/<date>/<chip>/
<assay>/<run>/<well>/, laid out as MEA-Analysis does, so one sorter's never
replace the other's or the standard analysis's. summary.json has the numbers
the comparison page shows, spikes.npz the kept neurons' spike times. A well
with no neurons has skipped.json instead. done.json lists every file with its
size; the well is done only when it matches (custom_lane.complete_unit).
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

import driver_schema
import nextflow_lane
from axon_lane import STEP_LINE, step_of
from custom_lane import MANIFEST, complete_unit
from slurm_backend import EXIT_COPY_INPUT, EXIT_COPY_RESULTS, EXIT_NO_NODE_SETTINGS, EXIT_SETUP, _q

LABEL = {"kilosort": "Kilosort", "lupin": "Lupin"}
EXIT_GPU_BUSY = nextflow_lane.EXIT_GPU_BUSY
EXIT_NO_SOFTWARE = 84
EXIT_CLEAN = 83
EXIT_SORT = 82
EXIT_MEASURE = 81
EXIT_REPORTS = 80
EXIT_GPU_MEMORY = 79
EXIT_MEMORY = 78
EXIT_SAY = {
    EXIT_GPU_BUSY: "the graphics card stayed busy with other work for the whole waiting time",
    EXIT_NO_SOFTWARE: "the Lupin software was not found on the cluster computer",
    EXIT_CLEAN: "reading and cleaning the recording failed",
    EXIT_SORT: "finding the neurons failed",
    EXIT_MEASURE: "measuring the neurons failed",
    EXIT_REPORTS: "the quality check or the pictures failed",
    EXIT_GPU_MEMORY: "the graphics card ran out of memory",
    EXIT_MEMORY: "the well needs more memory than one sorting job gets"}

# MEA-Analysis settings that are not passed on: this lane chooses the sorter
# and the folders itself, always starts fresh, and has no driver or project
# folder for the others.
NOT_PASSED = {"output_dir", "checkpoint_dir", "output_subdir_after_well", "reference", "type", "sorter", "docker",
              "skip_spikesorting", "force_restart", "reanalyze_bursts", "resume_from", "dry", "fixed_y"}
# Spikes this close in time (0.4 ms, MEA-Analysis's own duplicate check) are
# one spike; two sorters' neurons sharing half of theirs are one neuron.
SAME_SPIKE_MS = 0.4
SAME_NEURON = 0.5

__all__ = ["STEP_LINE", "complete_unit", "complete_well", "job_script", "mea_args", "recording_of", "same_neurons",
           "step_of", "well_folder", "well_result", "write_lane_files"]


def mea_args(options: dict) -> list[str]:
    """The Settings page's MEA-Analysis options that also hold for a sorted well."""
    return driver_schema.build_driver_args({k: v for k, v in options.items() if k not in NOT_PASSED})


def recording_of(h5, well: str | None) -> str:
    """The recording inside the file that has this well, as MEA-Analysis's
    driver finds it (a 24-well plate has one per row of wells)."""
    for name in sorted(h5["recordings"]) if "recordings" in h5 else []:
        if (well or "well000") in h5["recordings"][name]:
            return name
    return "rec0000"


def well_folder(rel: str, well: str | None) -> str:
    """A well's folder inside its date's results, as MEA-Analysis lays it out."""
    return str(PurePosixPath(rel).parent / (well or "well000"))


def complete_well(folder: Path, unit: str, dup_fix_ms: float, repeat_share: float = 0) -> bool:
    """Whether a well has its whole result, made with these double-count limits."""
    if not complete_unit(folder, unit):
        return False
    result = well_result(folder)
    return result is not None and ("skipped" in result or all(
        (result.get(k) or 0) == (v or 0) for k, v in (("dup_fix_ms", dup_fix_ms), ("repeat_share", repeat_share))))


def well_result(folder: Path) -> dict | None:
    """What one well's results say, or None when there are none (yet):
    {"skipped": why}, or summary.json."""
    if not (folder / "done.json").is_file():
        return None
    try:
        if (folder / "skipped.json").is_file():
            return {"skipped": str(json.loads((folder / "skipped.json").read_text())["reason"])}
        s = json.loads((folder / "summary.json").read_text())
        return {**s, "found": int(s["found"]), "kept": int(s["kept"]), "turned_away": dict(s["turned_away"] or {})}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def same_neurons(a: Path, b: Path) -> int | None:
    """How many kept neurons two results of one well have in common, by their
    spike times (spikes.npz); None when either has none to compare."""
    import numpy as np
    try:
        with np.load(a / "spikes.npz") as za, np.load(b / "spikes.npz") as zb:
            rate = float(za["sampling_frequency"])
            sides = [(z["samples"], z["units"], len(z["unit_ids"])) for z in (za, zb)]
    except (OSError, ValueError, KeyError):
        return None
    (sa, ua, na), (sb, ub, nb) = sides
    if not na or not nb:
        return 0
    order = np.argsort(sb, kind="stable")
    sb, ub, near = sb[order], ub[order], int(round(SAME_SPIKE_MS / 1000 * rate))
    first, last = np.searchsorted(sb, sa - near, "left"), np.searchsorted(sb, sa + near, "right")
    shared = np.zeros(na * nb, dtype=np.int64)
    for i in range(0, len(sa), 200_000):            # in pieces: bursts have many spikes at once
        n = last[i:i + 200_000] - first[i:i + 200_000]
        inside = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
        pairs = np.repeat(ua[i:i + 200_000].astype(np.int64), n) * nb + ub[np.repeat(first[i:i + 200_000], n) + inside]
        shared += np.bincount(pairs, minlength=na * nb)
    shared = shared.reshape(na, nb)
    either = np.bincount(ua, minlength=na)[:, None] + np.bincount(ub, minlength=nb)[None, :] - shared
    agree = shared / np.maximum(either, 1)
    # Each neuron counts once: a pair is each other's best match.
    best_b, best_a = agree.argmax(axis=1), agree.argmax(axis=0)
    return int(sum(agree[i, j] >= SAME_NEURON and best_a[j] == i for i, j in enumerate(best_b)))


def write_lane_files(out: Path, *, sorter: str, well: str | None, rec: str, args: list[str], cpus: int,
                     lupin_root: str, need_mib: int, wait_s: int, dup_fix_ms: float = 0,
                     repeat_share: float = 0) -> None:
    """The job's scripts and choices in its shared folder; the job copies .lane/ to scratch."""
    if sorter not in LABEL:
        raise ValueError(f"unknown spike sorter {sorter!r}")
    lane, here = out / ".lane", Path(__file__)
    lane.mkdir(parents=True, exist_ok=True)
    for name in ("sort_well.py", "lupin_sort.py"):
        (lane / name).write_text(here.with_name(name).read_text())
    (lane / "gpu_wait.sh").write_text(nextflow_lane.GPU_WAIT)
    (lane / "manifest.py").write_text(MANIFEST)
    (lane / "spec.json").write_text(json.dumps(
        {"sorter": sorter, "well": well or "well000", "rec": rec, "args": args, "cpus": int(cpus),
         "lupin_root": lupin_root, "need_mib": int(need_mib), "wait_s": int(wait_s),
         "dup_fix_ms": dup_fix_ms or None, "repeat_share": repeat_share or None}, indent=1))


def job_script(*, token: str, project: str, date: str, unit: str, sorter: str, well: str | None, nodes: list[dict],
               nas_rel: str, rel: str, scratch_root: str, results_root: str, hdf5_plugin_path: str,
               heartbeat_s: int = 600) -> str:
    """The batch script for one well. Reads .lane/ from its shared folder
    (write_lane_files). Every value is quoted for bash."""
    for p in (scratch_root, results_root):
        if not p.startswith("/") or len(PurePosixPath(p).parts) < 3:
            raise ValueError(f"{p} is not a safe folder for cluster jobs")
    if token in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise ValueError(f"bad job token {token!r}")
    for part in (project, date, unit, well or "well000"):
        if not part or part in (".", "..") or any(c in part for c in "/\n\r"):
            raise ValueError("Invalid project, date or well name")
    if any(PurePosixPath(r).is_absolute() or ".." in PurePosixPath(r).parts for r in (nas_rel, rel)):
        raise ValueError("Recordings must be inside the input folder")
    # MEA-Analysis takes the project, date, chip and run from the recording's
    # folders, counted back from the file.
    if len(PurePosixPath(rel).parts) != 4:
        raise ValueError(f"{rel} is not <chip>/<assay>/<run>/<recording>")
    if sorter not in LABEL:
        raise ValueError(f"unknown spike sorter {sorter!r}")
    cases = "".join(
        f"  {_q(n['node'])}) PY={_q(n['python'])}; REPO={_q(n['mea_repo'])}; NAS={_q(n['nas'])} ;;\n"
        for n in nodes)
    hide_card = "" if sorter == "kilosort" else "export CUDA_VISIBLE_DEVICES=\n"
    return f"""#!/bin/bash
# Spike sorting job written by MEA Bench: one well with {LABEL[sorter]}
set -u
umask 002
TOKEN={_q(token)}; P={_q(project)}; D={_q(date)}; UNIT={_q(unit)}; REL={_q(rel)}; WELLDIR={_q(well_folder(rel, well))}
NODE=$(hostname)
case "$NODE" in
{cases}  *) echo "MEA-BENCH: no settings for this computer ($NODE)"; exit {EXIT_NO_NODE_SETTINGS} ;;
esac
safe_folder() {{
  local p input
  p=$(realpath -m -- "$1") && input=$(realpath -m -- "$NAS") || return 1
  case "$p/" in /mnt/benshalom-nas/*|/mnt/ben-shalom_nas/*|"$input/"*|//) return 1 ;; esac
}}
safe_folder {_q(scratch_root)} && safe_folder {_q(results_root)}/"$TOKEN" || exit {EXIT_SETUP}
mkdir -p {_q(scratch_root)} || exit {EXIT_SETUP}
SCRATCH=$(readlink -f {_q(scratch_root)}) || exit {EXIT_SETUP}
W="$SCRATCH/$TOKEN"
OUT={_q(results_root)}/"$TOKEN"
SRC="$NAS"/{_q(nas_rel)}/"$REL"
KEEP=1; HB=""; NF=""; rc=0
finish() {{
  [ -n "$HB" ] && kill -- -"$HB" 2>/dev/null
  if [ "$KEEP" != 1 ] && [ -d "$W" ] && [ -O "$W" ] && [ ! -L "$W" ] && safe_folder "$W"; then
    rm -rf -- "$W" && echo "MEA-BENCH scratch deleted"
  fi
  printf '%s\\n' "$1" > "$OUT/exit_code.tmp" && mv -f "$OUT/exit_code.tmp" "$OUT/exit_code"
  echo "MEA-BENCH finished exit=$1"
  exit "$1"
}}
case "$W" in "$SCRATCH"/?*) ;; *) echo "MEA-BENCH: refusing scratch folder $W"; exit {EXIT_SETUP} ;; esac
trap 'echo "MEA-BENCH: stop requested"; [ -n "$NF" ] && kill -TERM -- -"$NF" 2>/dev/null; finish 143' TERM INT
# Never reuse or clear a directory belonging to an earlier run.
mkdir -- "$W" || finish {EXIT_SETUP}
KEEP=0
echo "MEA-BENCH node=$NODE job=${{SLURM_JOB_ID:-?}} cpus=${{SLURM_CPUS_PER_TASK:-?}} lane={sorter}"
mkdir -p "$W/tmp" "$W/res" && cp -R -- "$OUT/.lane" "$W/.lane" || finish {EXIT_SETUP}

# The recording (and the small .metadata file beside it), read from the NAS
# and never written there. MEA-Analysis names the results after its folders.
IN="$W/data/$P/$D/$REL"
mkdir -p "$(dirname "$IN")" || finish {EXIT_SETUP}
cp -- "$SRC" "$IN" || {{ echo "MEA-BENCH: could not copy $SRC"; finish {EXIT_COPY_INPUT}; }}
[ ! -f "$(dirname "$SRC")/.metadata" ] || cp -- "$(dirname "$SRC")/.metadata" "$(dirname "$IN")/.metadata" || finish {EXIT_COPY_INPUT}
echo "MEA-BENCH recording copied to $NODE:$W"

unset PYTHONHOME PYTHONPATH
[ -f "$(dirname "$PY")/../pyvenv.cfg" ] && export VIRTUAL_ENV="$(dirname "$(dirname "$PY")")"
export PATH="$(dirname "$PY"):$PATH" HDF5_PLUGIN_PATH={_q(hdf5_plugin_path)} PYTHONDONTWRITEBYTECODE=1 PYTORCH_ALLOC_CONF=expandable_segments:True \\
  TMPDIR="$W/tmp" NUMBA_CACHE_DIR="$W/tmp/numba" MPLCONFIGDIR="$W/tmp/mpl" XDG_CACHE_HOME="$W/tmp/cache"
{hide_card}ulimit -n "$(ulimit -Hn)" 2>/dev/null
cd "$W" || finish {EXIT_SETUP}

setsid bash -c 'start=$SECONDS; while sleep "$1"; do
    echo "MEA-BENCH still running ($(( (SECONDS - start) / 60 )) min)"
  done' heartbeat {int(heartbeat_s)} &
HB=$!
echo "------------------------------------------------------------------------"
# In its own process group, so a stop reaches every process of it.
setsid "$PY" -u "$W/.lane/sort_well.py" "$W/.lane/spec.json" "$REPO" "$IN" "$W/res" "$W/tmp" > "$W/run.out" 2>&1 &
NF=$!
tail -n +1 -f --pid="$NF" "$W/run.out" | grep --line-buffered -v '^\\s*$\\|h5 compression library' &
wait "$NF"; rc=$?; NF=""
sleep 1
echo "------------------------------------------------------------------------"
case $rc in
  0|10) ;;
  75) rc={EXIT_GPU_BUSY} ;;
  74) rc={EXIT_NO_SOFTWARE} ;;
  *) echo "MEA-BENCH analysis exit=$rc"
     if grep -q "CUDA out of memory" "$W/run.out"; then rc={EXIT_GPU_MEMORY}
     elif grep -q "^concurrent.futures.process.BrokenProcessPool\\|^MemoryError\\|_ArrayMemoryError" "$W/run.out"; then rc={EXIT_MEMORY}
     else case "$(grep -o '^MEA-BENCH step [1-4]' "$W/run.out" | tail -1)" in
       *4) rc={EXIT_REPORTS} ;; *3) rc={EXIT_MEASURE} ;; *2) rc={EXIT_SORT} ;; *) rc={EXIT_CLEAN} ;;
     esac; fi ;;
esac

# The well's results and log to the shared folder; done.json only when
# everything worked; scratch goes only once the copy is checked.
R="$OUT/results/$P/$D/$WELLDIR"
mkdir -p "$R" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
cp -- "$W/run.out" "$R/run.log" 2>/dev/null
if [ $rc = 0 ] || [ $rc = 10 ]; then
  MADE="$W/res/$P/$D/$WELLDIR"
  [ -f "$MADE/summary.json" ] || [ -f "$MADE/skipped.json" ] || {{
    echo "MEA-BENCH: no results where they were expected ($MADE)"; finish {EXIT_REPORTS}; }}
  # The cleaned recording (binary/, tens of GB) never leaves the scratch disk.
  listing() {{ (cd "$1" && find . -type f ! -path ./run.log ! -path './binary/*' -printf '%P %s\\n' | LC_ALL=C sort); }}
  rsync -a --exclude=/binary/ "$MADE/" "$R/" && [ "$(listing "$MADE")" = "$(listing "$R")" ] || {{
    echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"; KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  "$PY" "$W/.lane/manifest.py" "$R" "$UNIT" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  echo "MEA-BENCH results copied and checked"
  rc=0
fi
finish "$rc"
"""
