"""Axonal tracking as a lane: one cluster job per well of an AxonTracking scan.

A job runs axon_recon.py with the axon folder every cluster computer shares
(cfg.axon_root: its own Python, and mea_modules from Adam Weiner's MEA
repository), on any computer of the cluster:

  1. prepare: the well's recordings are read from the NAS (never copied there
     or changed), cleaned, and joined on their shared electrodes;
  2. sort: Kilosort4 finds the neurons, on the graphics card, or on the
     processor when the card has too little memory free;
  3. recover: each neuron's axon is tracked across the whole chip.

The results go to <axon results>/<project>/<date>/<well>/: neurons.csv,
summary.json, all_axons.png, one folder per neuron under units/, the spike
times and the log. A well with nothing to track has skipped.json with the
reason instead. done.json lists every file with its size; the Bench counts the
well as done only when it matches (custom_lane.complete_unit). The large
in-between files stay on the computer's fast disk and are deleted with it.
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path, PurePosixPath

from custom_lane import MANIFEST, complete_unit
from slurm_backend import EXIT_COPY_RESULTS, EXIT_NO_NODE_SETTINGS, EXIT_SETUP, _q

EXIT_NO_SOFTWARE = 89
EXIT_NO_RECORDING = 88
EXIT_PREPARE = 87
EXIT_SORT = 86
EXIT_RECOVER = 85
EXIT_SAY = {
    EXIT_NO_SOFTWARE: "the axonal tracking software was not found on the cluster computer",
    EXIT_NO_RECORDING: "the cluster computer could not read the recording from the NAS",
    EXIT_PREPARE: "reading and cleaning the recording failed",
    EXIT_SORT: "finding the neurons failed",
    EXIT_RECOVER: "tracking the axons failed"}
STEPS = (("prepare", "Reading the recording", EXIT_PREPARE),
         ("sort", "Finding neurons", EXIT_SORT),
         ("recover", "Tracking axons", EXIT_RECOVER))
# The step a job is in, as its log says it.
STEP_LINE = re.compile(r"^MEA-BENCH step (\d) of (\d) · (.+)$", re.M)

__all__ = ["complete_unit", "job_script", "neurons", "step_of", "well_result", "write_lane_files"]


def step_of(log_text: str) -> str | None:
    """"2 of 3 · Finding neurons": the last step a job's log names."""
    found = STEP_LINE.findall(log_text)
    return "{} of {} · {}".format(*found[-1]) if found else None


def well_result(folder: Path) -> dict | None:
    """What one well's results say, or None when there are none (yet):
    {"skipped": why}, or its numbers from summary.json."""
    if not (folder / "done.json").is_file():
        return None
    try:
        if (folder / "skipped.json").is_file():
            return {"skipped": str(json.loads((folder / "skipped.json").read_text())["reason"])}
        s = json.loads((folder / "summary.json").read_text())
        return {"neurons": int(s["neurons"]), "axons": int(s["with_axon"]),
                "velocity_m_s": s.get("median_velocity_m_s"), "length_um": s.get("median_length_um"),
                "errors": int(s.get("errors") or 0)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def neurons(folder: Path) -> list[dict]:
    """The well's neurons for the results page, in neurons.csv's order."""
    def number(row, key):
        try:
            return float(row.get(key) or "")
        except ValueError:
            return None
    with open(folder / "neurons.csv", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [{"unit": r["unit"], "status": r["status"], "spikes": int(number(r, "spikes") or 0),
             "branches": int(number(r, "branches") or 0), "length_um": number(r, "total_length_um"),
             "velocity_m_s": number(r, "velocity_m_s"),
             "picture": (folder / "units" / f"unit_{r['unit']}" / "footprint.png").is_file()} for r in rows]


def write_lane_files(out: Path) -> None:
    """The job's scripts in its shared folder; the job copies .lane/ to scratch."""
    lane = out / ".lane"
    lane.mkdir(parents=True, exist_ok=True)
    (lane / "axon_recon.py").write_text(Path(__file__).with_name("axon_recon.py").read_text())
    (lane / "manifest.py").write_text(MANIFEST)


def job_script(*, token: str, project: str, date: str, unit: str, well: str | None, nodes: list[dict],
               nas_rel: str, rel: str, scratch_root: str, results_root: str, axon_root: str,
               hdf5_plugin_path: str, cpus: int, need_mib: int, heartbeat_s: int = 600) -> str:
    """The batch script for one well. Every value is quoted for bash."""
    for p in (scratch_root, results_root, axon_root):
        if not p.startswith("/") or len(PurePosixPath(p).parts) < 3:
            raise ValueError(f"{p} is not a safe folder for cluster jobs")
    if token in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise ValueError(f"bad job token {token!r}")
    for part in (project, date, unit):
        if not part or part in (".", "..") or any(c in part for c in "/\n\r"):
            raise ValueError("Invalid project, date or well name")
    if any(PurePosixPath(r).is_absolute() or ".." in PurePosixPath(r).parts for r in (nas_rel, rel)):
        raise ValueError("Recordings must be inside the input folder")
    cases = "".join(f"  {_q(n['node'])}) NAS={_q(n['nas'])} ;;\n" for n in nodes)
    steps = ""
    for i, (name, words, code) in enumerate(STEPS, 1):
        args = '"$SRC" "$WELL" "$O"' if name == "prepare" else '"$O"'
        card = ""
        if name == "sort":
            card = f"""  FREE=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc 0-9)
  if [ "${{FREE:-0}}" -ge {int(need_mib)} ]; then
    echo "MEA-BENCH graphics card: $FREE MiB free"
  else
    echo "MEA-BENCH graphics card: only ${{FREE:-0}} MiB free; using the processor, which takes longer"
    export CUDA_VISIBLE_DEVICES=
  fi
"""
        retry = ""
        if name == "sort":
            retry = f"""  if [ $rc != 0 ] && [ $rc != 10 ] && grep -q "CUDA out of memory\\|OutOfMemoryError" "$W/run-sort.out"; then
    echo "MEA-BENCH the graphics card ran out of memory; using the processor, which takes longer"
    export CUDA_VISIBLE_DEVICES=
    run sort {args}
  fi
"""
        steps += f"""if [ $rc = 0 ]; then
  echo "MEA-BENCH step {i} of {len(STEPS)} · {words}"
{card}  run {name} {args}
{retry}  [ $rc = 0 ] || [ $rc = 10 ] || {{ echo "MEA-BENCH {name} exit=$rc"; rc={code}; }}
fi
"""
    return f"""#!/bin/bash
# Axonal tracking job written by MEA Bench: one well
set -u
umask 002
TOKEN={_q(token)}; P={_q(project)}; D={_q(date)}; UNIT={_q(unit)}; WELL={_q(well or "well000")}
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
SRC="$NAS"/{_q(nas_rel)}/{_q(rel)}
AXON={_q(axon_root)}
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
[ -x "$AXON/venv/bin/python" ] && [ -d "$AXON/modules/mea_modules" ] || {{ echo "MEA-BENCH: no axonal tracking software in $AXON"; finish {EXIT_NO_SOFTWARE}; }}
[ -r "$SRC" ] || {{ echo "MEA-BENCH: cannot read $SRC"; finish {EXIT_NO_RECORDING}; }}
# Never reuse or clear a directory belonging to an earlier run.
mkdir -- "$W" || finish {EXIT_SETUP}
KEEP=0
echo "MEA-BENCH node=$NODE job=${{SLURM_JOB_ID:-?}} cpus=${{SLURM_CPUS_PER_TASK:-?}} lane=axon"
mkdir -p "$W/tmp" && cp -R -- "$OUT/.lane" "$W/.lane" || finish {EXIT_SETUP}
export HDF5_PLUGIN_PATH={_q(hdf5_plugin_path)} PYTHONPATH="$AXON/modules" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \\
  TMPDIR="$W/tmp" NUMBA_CACHE_DIR="$W/tmp/numba" MPLCONFIGDIR="$W/tmp/mpl" XDG_CACHE_HOME="$W/tmp/cache"
ulimit -n "$(ulimit -Hn)" 2>/dev/null
O="$W/out"
cd "$W" || finish {EXIT_SETUP}

setsid bash -c 'start=$SECONDS; while sleep "$1"; do
    echo "MEA-BENCH still running ($(( (SECONDS - start) / 60 )) min)"
  done' heartbeat {int(heartbeat_s)} &
HB=$!
run() {{  # <step> <args...>: in its own process group, so a stop reaches every process of it
  local name=$1; shift
  setsid "$AXON/venv/bin/python" -u "$W/.lane/axon_recon.py" "$name" "$@" --jobs {int(cpus)} > "$W/run-$name.out" 2>&1 &
  NF=$!
  tail -n +1 -f --pid="$NF" "$W/run-$name.out" | grep --line-buffered -v '^\\s*$\\|h5 compression library' &
  wait "$NF"; rc=$?; NF=""
  sleep 1
}}
echo "------------------------------------------------------------------------"
{steps}echo "------------------------------------------------------------------------"

# The well's results and log to the shared folder; done.json only when
# everything worked; scratch goes only once the copy is checked.
R="$OUT/results/$P/$D/$UNIT"
mkdir -p "$R" "$W/res" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
cat "$W"/run-*.out > "$R/run.log" 2>/dev/null
if [ $rc = 0 ] || [ $rc = 10 ]; then
  for f in prepare.json sort/sort.json sort/spikes.npz skipped.json axons/neurons.csv axons/summary.json axons/all_axons.png \\
           axons/electrodes_xy.npy axons/unit_ids.json axons/units; do
    [ ! -e "$O/$f" ] || mv -- "$O/$f" "$W/res/" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  done
  listing() {{ (cd "$1" && find . -type f ! -path ./run.log -printf '%P %s\\n' | LC_ALL=C sort); }}
  rsync -a "$W/res/" "$R/" && [ "$(listing "$W/res")" = "$(listing "$R")" ] || {{
    echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"; KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  "$AXON/venv/bin/python" "$W/.lane/manifest.py" "$R" "$UNIT" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  [ $rc = 10 ] && echo "MEA-BENCH nothing to track in this well"
  echo "MEA-BENCH results copied and checked"
  rc=0
fi
finish "$rc"
"""
