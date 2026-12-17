"""Varda's Nextflow pipeline (MEA-ephys-pipeline_UCD) as a second lane.

Only for dates someone picks: the Master Sheet and watched projects use the
Bench's own pipeline. Results go to <Nextflow results>/<project>/<date>/, next
to the Bench's own results folder, never into it.

A job runs on one of the two towers, with that computer's
GPU booked:

  1. copy the selected recordings from the NAS to the computer's fast disk;
  2. list each recording's wells and write the converter's inputs (PREPARE);
  3. Maxwell conversion, then every scientific stage (main_stages.nf
     --stage all). Kilosort4 starts only once the GPU has enough free memory
     (GPU_WAIT): labtower1's GPU is shared with work outside Slurm;
  4. copy each well's final bundle (`<unit>.exported`, which carries every
     earlier stage's views) and Nextflow's own reports to the shared folder,
     check the copy, and only then delete the scratch copy.

It prints a line every few minutes: Varda's packaging steps can be silent for
an hour, and the Bench stops a job whose log goes quiet (stall_minutes).

The shared setup is <nextflow root> (mea_env.sh: Java, Nextflow, the pipeline
checkout and the Apptainer images), the same path on every computer.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

from slurm_backend import EXIT_COPY_INPUT, EXIT_COPY_RESULTS, EXIT_NO_NODE_SETTINGS, EXIT_SETUP, _q

TOWERS = ("benshalom-labtower1", "benshalom-labtower2")


def complete_bundle(folder: Path, unit: str) -> bool:
    """A directory can exist halfway through a copy. Check the export's file list."""
    try:
        bundle = json.loads((folder / "bundle.json").read_text())
        if not isinstance(bundle, dict) or bundle.get("unit_id") != unit or bundle.get("stage") != "exported":
            return False
        files = bundle.get("files")
        if not isinstance(files, dict) or not files:
            return False
        root = (folder / "data").resolve()
        for name, info in files.items():
            path = (root / name).resolve()
            if root not in path.parents or not path.is_file() or path.stat().st_size != info["bytes"]:
                return False
        return True
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return False


# The job's own steps, beside slurm_backend's.
EXIT_NO_NEXTFLOW = 93
EXIT_NO_WELLS = 92
EXIT_GPU_BUSY = 91
EXIT_SAY = {
    EXIT_NO_NEXTFLOW: "the cluster computer has no Nextflow setup (mea_env.sh in the Nextflow folder)",
    EXIT_NO_WELLS: "none of the date's recordings had a well to analyse",
    EXIT_GPU_BUSY: "the GPU never had enough free memory for Kilosort4: something outside the "
                   "cluster was using it",
}

# Per-task resources, as fractions of the job. Measured on one MaxTwo well
# (3,000,400 frames x 1,020 channels, 2026-12-11): postprocessing ran out of
# memory at 12 GB; packaging used 15.2 GB of a 16 GB job.
HEAVY = ("preprocessing", "spikesort_kilosort4", "nwb_ecephys", "bundle_stage", "verify_stage")
LIGHT = ("job_dispatch", "curation", "visualization", "results_collector", "burst_detection",
         "report_generation", "nwb_units")


def unit_name(*parts: str) -> str:
    """A unit id the converter accepts: ^[A-Za-z0-9][A-Za-z0-9_.:-]{0,239}$."""
    name = re.sub(r"[^A-Za-z0-9_.:-]", "_", "_".join(p for p in parts if p))
    return ("u" + name if not name[:1].isalnum() else name)[:240]


def resources(cpus: int, mem_gb: int) -> dict:
    """process_resources for main_stages.nf, sized to one job. Heavy tasks get
    half the job so two wells can overlap; postprocessing gets all but 4 GB."""
    usable = max(4, mem_gb - 2)                    # 2 GB for Nextflow itself
    half_cpu, half_mem = max(1, cpus // 2), max(2, usable // 2)
    out = {name: {"cpus": half_cpu, "memory": f"{half_mem} GB", "time": "24 h"} for name in HEAVY}
    out["postprocessing"] = {"cpus": half_cpu, "memory": f"{max(2, usable - 2)} GB", "time": "24 h"}
    out.update({name: {"cpus": 2, "memory": "6 GB", "time": "12 h"} for name in LIGHT})
    return out


def spec(*, project: str, date: str, recordings: list[dict], cpus: int, mem_gb: int,
         ks4_image: str, stage_args: list[str], ks4_params: str = "scripts/params_no_motion.json",
         ks4_batch_size: int | None = None) -> dict:
    """What one job analyses and how. `recordings`: [{"rel", "wells"}], `rel`
    under the date folder, `wells` None for every well in the file.
    `ks4_params`: Kilosort4's settings in the pipeline checkout; the job passes
    them as --params_file, with batch_size replaced when `ks4_batch_size` is set
    (the same on every computer, so a result never depends on which sorted it)."""
    return {"project": project, "date": date, "run_id": unit_name(project, date),
            "recordings": recordings, "stage_args": list(stage_args),
            "ks4": {"params": ks4_params, "batch_size": ks4_batch_size},
            "science": {"container_images": {"ks4": ks4_image},
                        "process_resources": resources(cpus, mem_gb)}}


# Written next to the job as .lane/prepare.py and run with the computer's
# analysis Python (which has h5py): the converter's three JSON files and the
# stages' settings, for the recordings copied to <data>.
PREPARE = r'''
import json, re, sys
from pathlib import Path
import h5py

spec = json.loads(Path(sys.argv[1]).read_text())
data, conv = Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
repo = Path(sys.argv[4]) if len(sys.argv) > 4 else None


def unit_name(*parts):
    name = re.sub(r"[^A-Za-z0-9_.:-]", "_", "_".join(p for p in parts if p))
    return ("u" + name if not name[:1].isalnum() else name)[:240]


recordings, bindings, units = [], [], []
for rec in spec["recordings"]:
    path = data / rec["rel"]
    uri = path.as_uri()
    parts = Path(rec["rel"]).parts          # <chip>/<assay>/<run>/data.raw.h5
    chip, run = parts[0], parts[-2]
    with h5py.File(path, "r") as f:
        wells = sorted(f["wells"]) if "wells" in f else None
    if wells is None:                       # MaxOne: one recording, no wells
        recordings.append({"input_uri": uri, "data_format": "maxone"})
        names = ["recording"]
    else:
        names = [w for w in (rec.get("wells") or wells) if w in wells]
        if not names:
            continue
        recordings.append({"input_uri": uri, "data_format": "maxtwo", "wells": wells,
                           "well_filter": names})
    for name in names:
        unit = unit_name(spec["project"], spec["date"], chip, run, "" if name == "recording" else name)
        bindings.append({"input_uri": uri, "unit_name": name, "metadata": {"unit_id": unit}})
        units.append(unit)
if not units:
    print("MEA-BENCH: no well to analyse in", ", ".join(r["rel"] for r in spec["recordings"]))
    sys.exit(3)
(conv / "config").mkdir(parents=True, exist_ok=True)
(conv / "results").mkdir(parents=True, exist_ok=True)
(conv / "config" / "recordings.json").write_text(json.dumps(recordings, indent=2))
(conv / "config" / "unit-bindings.json").write_text(json.dumps(bindings, indent=2))
(conv / "config" / "conversion.json").write_text(json.dumps({
    "recordings_file": str(conv / "config" / "recordings.json"),
    "unit_bindings_file": str(conv / "config" / "unit-bindings.json"),
    "settings": {}, "output_uri": str(conv / "results"), "run_id": spec["run_id"],
    "step_id": "convert"}, indent=2))
(conv / "science.json").write_text(json.dumps(spec["science"], indent=2))
ks4 = spec.get("ks4") or {}
if ks4.get("params") and repo is not None:
    try:
        params = json.loads((repo / ks4["params"]).read_text())
    except (OSError, ValueError) as exc:
        print("MEA-BENCH: cannot read the Kilosort4 settings", repo / ks4["params"], "-", exc)
        sys.exit(4)
    if ks4.get("batch_size"):
        params["spikesorting"]["kilosort4"]["sorter"]["batch_size"] = int(ks4["batch_size"])
    if spec.get("job_dispatch"):
        params["job_dispatch"] = spec["job_dispatch"]
    (conv / "params.json").write_text(json.dumps(params, indent=2))
    print("MEA-BENCH Kilosort4 settings:", ks4["params"],
          "batch_size", params["spikesorting"]["kilosort4"]["sorter"].get("batch_size"))
print("MEA-BENCH units:", len(units), " ".join(units))
'''

# Kilosort4's beforeScript: wait for <MiB> free on the GPU, at most <seconds>.
GPU_WAIT = r'''#!/bin/bash
need=$1; limit=$2; log=$3; end=$((SECONDS + limit)); said=0
while :; do
  free=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -dc 0-9)
  if [ -n "$free" ] && [ "$free" -ge "$need" ]; then
    echo "MEA-BENCH GPU: ${free} MiB free, Kilosort4 starts" >> "$log"; exit 0
  fi
  if [ $SECONDS -ge $end ]; then
    echo "MEA-BENCH GPU: only ${free:-?} MiB free after waiting ${limit}s; Kilosort4 not started" >> "$log"
    touch "$(dirname "$log")/.gpu-busy"; exit 75
  fi
  [ $said = 1 ] || echo "MEA-BENCH GPU: only ${free:-?} MiB free, waiting for ${need} MiB" >> "$log"
  said=1; sleep 60
done
'''


def bench_config(*, nextflow_root: str, gpu_wait: str, need_mib: int, wait_s: int, log: str) -> str:
    """The stages' Nextflow config for one job: the shared one, plus the GPU wait."""
    return (f"includeConfig {json.dumps(str(PurePosixPath(nextflow_root) / 'mea_bench.config'))}\n"
            "process {\n"
            "    withName: spikesort_kilosort4 {\n"
            f"        beforeScript = {json.dumps(f'bash {_q(gpu_wait)} {need_mib} {wait_s} {_q(log)}')}\n"
            "    }\n"
            "}\n")


# The converter's own config with Apptainer (README_LOCAL.md, Route 3), sized
# to the Slurm allocation rather than the whole computer.
CONVERSION_CONFIG = """includeConfig "${System.getenv('MEA_REPO')}/pipeline/nextflow_conversion.config"
def e = { String k, String d = null -> System.getenv(k) ?: d }
process.executor = 'local'
executor {
    name = 'local'
    cpus = e('SLURM_CPUS_PER_TASK', '4') as int
    memory = "${Math.max(1024, (e('SLURM_MEM_PER_NODE', '16384') as long) - 2048)} MB"
}
docker.enabled = false
apptainer {
    enabled = true
    autoMounts = true
    cacheDir = e('NXF_APPTAINER_CACHEDIR')
    runOptions = '-B /mnt/mea-scratch'
    envWhitelist = ['AWS_EC2_METADATA_DISABLED']
}
"""


def write_lane_files(out: Path, *, job_spec: dict, scratch_root: str, token: str,
                     nextflow_root: str, need_mib: int, wait_s: int) -> None:
    """The job's inputs in its shared folder; the job copies .lane/ to scratch."""
    w = PurePosixPath(scratch_root) / token
    lane = out / ".lane"
    lane.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(job_spec, indent=2))
    (lane / "prepare.py").write_text(PREPARE)
    (lane / "gpu_wait.sh").write_text(GPU_WAIT)
    (lane / "conversion.config").write_text(CONVERSION_CONFIG)
    (lane / "bench.config").write_text(bench_config(
        nextflow_root=nextflow_root, gpu_wait=str(w / ".lane" / "gpu_wait.sh"),
        need_mib=need_mib, wait_s=wait_s, log=str(w / "lane.log")))


def job_script(*, token: str, project: str, date: str, nodes: list[dict], nas_rel: str,
               recordings: list[str], scratch_root: str, results_root: str,
               nextflow_root: str, hdf5_plugin_path: str, heartbeat_s: int = 600) -> str:
    """The batch script for one Nextflow job. Reads spec.json and .lane/ from
    its shared folder (write_lane_files). Every value is quoted for bash."""
    for p in (scratch_root, results_root, nextflow_root):
        if not p.startswith("/") or len(PurePosixPath(p).parts) < 3:
            raise ValueError(f"{p} is not a safe folder for cluster jobs")
    if token in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise ValueError(f"bad job token {token!r}")
    for part in (project, date):
        if not part or part in (".", "..") or any(c in part for c in "/\n\r"):
            raise ValueError("Invalid project or date name")
    if any(PurePosixPath(r).is_absolute() or ".." in PurePosixPath(r).parts
           for r in [nas_rel, *recordings]):
        raise ValueError("Recordings must be inside the input folder")
    cases = "".join(
        f"  {_q(n['node'])}) PY={_q(n['python'])}; NAS={_q(n['nas'])} ;;\n" for n in nodes)
    recs = " ".join(_q(r) for r in recordings)
    return f"""#!/bin/bash
# Nextflow job written by MEA Bench.
set -u
umask 002
TOKEN={_q(token)}; P={_q(project)}; D={_q(date)}
NODE=$(hostname)
case "$NODE" in
{cases}  *) echo "MEA-BENCH: no settings for this computer ($NODE)"; exit {EXIT_NO_NODE_SETTINGS} ;;
esac
# The real path: the converter only takes files under the resolved folders it was given.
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
SRC="$NAS"/{_q(nas_rel)}
export HDF5_PLUGIN_PATH={_q(hdf5_plugin_path)} AWS_EC2_METADATA_DISABLED=true
KEEP=1; HB=""; NF=""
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
source {_q(str(PurePosixPath(nextflow_root) / "mea_env.sh"))} || {{ echo "MEA-BENCH: no Nextflow setup"; finish {EXIT_NO_NEXTFLOW}; }}
command -v nextflow >/dev/null || {{ echo "MEA-BENCH: nextflow not found"; finish {EXIT_NO_NEXTFLOW}; }}
# Never reuse or clear a directory belonging to an earlier run.
mkdir -- "$W" || finish {EXIT_SETUP}
# The recovery job only sweeps scratch after seeing this marker.
KEEP=0
echo "MEA-BENCH node=$NODE job=${{SLURM_JOB_ID:-?}} cpus=${{SLURM_CPUS_PER_TASK:-?}} gpu=${{CUDA_VISIBLE_DEVICES:-none}} lane=nextflow"
mkdir -p "$W/data" "$W/conversion" "$W/results" || finish {EXIT_SETUP}
cp -R -- "$OUT/.lane" "$W/.lane" && cp -- "$OUT/spec.json" "$W/spec.json" || finish {EXIT_SETUP}
: > "$W/lane.log"

# The recordings, read from the NAS and never written there.
for rel in {recs}; do
  mkdir -p "$(dirname "$W/data/$rel")" || finish {EXIT_SETUP}
  cp -- "$SRC/$rel" "$W/data/$rel" || {{ echo "MEA-BENCH: could not copy $SRC/$rel"; finish {EXIT_COPY_INPUT}; }}
done
echo "MEA-BENCH recordings copied to $NODE:$W"
"$PY" "$W/.lane/prepare.py" "$W/spec.json" "$W/data" "$W/conversion" "$MEA_REPO"
case $? in 0) ;; 3) finish {EXIT_NO_WELLS} ;; *) finish {EXIT_SETUP} ;; esac

# Something every few minutes, so a long quiet step is not taken for a stuck job.
# In its own process group: ending it must end its sleep too, which holds the log open.
setsid bash -c 'start=$SECONDS; while sleep "$1"; do
    echo "MEA-BENCH still running ($(( (SECONDS - start) / 60 )) min): $(grep -h "Submitted process\\|MEA-BENCH GPU" "$2"/run-*.out "$2/lane.log" 2>/dev/null | tail -1 | cut -c1-160)"
  done' heartbeat {int(heartbeat_s)} "$W" &
HB=$!
echo "------------------------------------------------------------------------"
run_nf() {{  # <name> <args...>: Nextflow in its own process group, so a stop reaches every task
  local name=$1; shift
  setsid nextflow -log "$W/$name.nextflow.log" "$@" > "$W/run-$name.out" 2>&1 &
  NF=$!
  tail -n +1 -f --pid="$NF" "$W/run-$name.out" | grep --line-buffered -v '^\\s*$' &
  wait "$NF"; local rc=$?
  NF=""
  sleep 1
  return $rc
}}
cd "$W/conversion"
run_nf conversion -C "$W/.lane/conversion.config" run "$MEA_REPO/pipeline/main_conversion.nf" \\
  -lib "$MEA_REPO/pipeline/components/maxwell-native/lib" \\
  -params-file "$W/conversion/config/conversion.json" -work-dir "$W/conversion/work"
rc=$?
echo "MEA-BENCH conversion exit=$rc"
if [ $rc = 0 ]; then
  UNITS="$W/conversion/results/bridge/$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$W/spec.json")/convert/units.json"
  cd "$MEA_REPO"
  mapfile -t STAGE_ARGS < <("$PY" -c 'import json,sys; print("\\n".join(json.load(open(sys.argv[1]))["stage_args"]), end="")' "$W/spec.json")
  [ -f "$W/conversion/params.json" ] && STAGE_ARGS+=(--params_file "$W/conversion/params.json")
  run_nf science -C "$W/.lane/bench.config" run pipeline/main_stages.nf \\
    -params-file "$W/conversion/science.json" --stage all --units_file "$UNITS" \\
    "${{STAGE_ARGS[@]}}" --results_path "$W/results" -work-dir "$W/work" \\
    -with-trace "$W/trace.txt" -with-report "$W/report.html" -with-timeline "$W/timeline.html"
  rc=$?
  echo "MEA-BENCH science exit=$rc"
fi
cat "$W/lane.log"
[ -f "$W/.gpu-busy" ] && [ $rc != 0 ] && rc={EXIT_GPU_BUSY}
echo "------------------------------------------------------------------------"

# Each well's final bundle and Nextflow's own reports, to the shared folder;
# scratch goes only once the copy is checked.
R="$OUT/results/$P/$D"
mkdir -p "$R/nextflow/$TOKEN" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
for f in trace.txt report.html timeline.html conversion/report.html conversion/timeline.html conversion/trace.txt \\
         run-conversion.out run-science.out conversion.nextflow.log science.nextflow.log lane.log; do
  [ -f "$W/$f" ] || continue
  cp -- "$W/$f" "$R/nextflow/$TOKEN/$(echo "$f" | tr / -)" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
done
# A preprocessing task can report success yet leave only an error.txt.
# Preserve these diagnostics before the job clears its own temporary files.
if [ "$rc" != 0 ] && [ -d "$W/work" ]; then
  (
    cd "$W/work" || exit 1
    find . -type f \\( -name error.txt -o -name .command.err \\) -size +0c -print0 |
      while IFS= read -r -d '' f; do
        printf '\\n--- %s ---\\n' "$f"
        tail -c 65536 -- "$f" || exit 1
      done
  ) > "$R/nextflow/$TOKEN/stage-errors.log" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
fi
listing() {{ (cd "$1" && find . -type f -printf '%P %s\\n' | LC_ALL=C sort); }}
if [ -d "$W/results/export/bundles" ]; then
  if ! mkdir -p "$R/bundles" || ! rsync -a "$W/results/export/bundles/" "$R/bundles/" ||
     [ "$(listing "$W/results/export/bundles")" != "$(listing "$R/bundles")" ]; then
    echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"
    KEEP=1
    finish {EXIT_COPY_RESULTS}
  fi
  echo "MEA-BENCH results copied and checked"
fi
finish "$rc"
"""
