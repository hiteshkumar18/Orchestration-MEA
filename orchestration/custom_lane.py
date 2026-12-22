"""Custom pipelines (recipes.py) as a lane: one cluster job per well.

A job carries out its recipe's plan in order, on one of the two towers:

  1. copy the well's recording from the NAS to the computer's fast disk, under
     <project>/<date>/, so MEA-Analysis names its results as it always does;
  2. the plan's phases in order (recipes.plan). Nextflow starts from its own
     NWB conversion (PREPARE and the conversion config come from
     nextflow_lane) when step 1 is Nextflow's, else from MEA-Analysis's
     reading of the well, read by its dispatcher's SpikeInterface loader
     (RAW_DISPATCH). Each Nextflow stage runs in turn (main_stages.nf --stage
     <stage>, each taking the bundle the one before published), or --stage
     all when every later step is Nextflow's; an import stage takes what the
     MEA-Analysis phase before it saved in outside/;
  3. MEA-Analysis's steps (STANDARD_STEPS, with the computer's analysis
     Python and its MEA-Analysis folder) on what came before: the Maxwell
     file, or what Nextflow handed over (its NWB file, cleaned recording,
     sorting or analyzer, read with SpikeInterface). MEA-Analysis is used as
     it is, never changed;
  4. copy the well's results to <custom results>/<project>/<date>/<recipe
     folder>/<well>/: the last Nextflow bundle, MEA-Analysis's folder, the
     logs and the recipe. done.json lists every file with its size; the Bench
     counts the well as done only when it matches (complete_unit). Scratch is
     deleted only once the copy is checked.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath

import nextflow_lane
import recipes
from slurm_backend import EXIT_COPY_INPUT, EXIT_COPY_RESULTS, EXIT_NO_NODE_SETTINGS, EXIT_SETUP, _q

EXIT_GPU_BUSY = nextflow_lane.EXIT_GPU_BUSY
EXIT_NO_WELLS = nextflow_lane.EXIT_NO_WELLS
EXIT_NO_NEXTFLOW = nextflow_lane.EXIT_NO_NEXTFLOW
EXIT_STANDARD = 90
EXIT_SAY = {**nextflow_lane.EXIT_SAY,
            EXIT_STANDARD: "MEA Orchestration's steps stopped with an error; the well's log says where"}

# Nextflow's dispatcher on MEA-Analysis's reading of the well, with its own
# SpikeInterface loader: the samples as a raw binary file with its probe, and
# how to read them (spikeinterface_info.json), staged as its ecephys_session.
# Not a SpikeInterface folder: the dispatch boundary refuses binary.json and
# si_folder.json in its source. The other values are the dispatcher's
# defaults. Given to it through --params_file (the job_dispatch section).
RAW_DISPATCH = {"input": "spikeinterface",
                "spikeinterface_info": "../data/ecephys_session/spikeinterface_info.json",
                "split_segments": True, "split_groups": True, "debug": False, "debug_duration": 30,
                "skip_timestamps_check": False, "multi_session": False, "min_recording_duration": -1}

# Each import: its stage, the folder its bundle is published under, and what
# the MEA-Analysis phase before it saved in outside/.
IMPORT_STAGE = {"prepared": ("import_prepared", "preprocessing", "recording"),
                "sorted": ("import_sorted", "sorting", "sorting"),
                "analyzed": ("import_analyzed", "analysis", "tidied"),
                "reported": ("import_reported", "reporting", "report")}


def complete_unit(folder: Path, unit: str) -> bool:
    """A well's results are complete when done.json names this well and every
    file it lists is there with its size."""
    try:
        done = json.loads((folder / "done.json").read_text())
        if not isinstance(done, dict) or done.get("unit") != unit:
            return False
        files = done.get("files")
        if not isinstance(files, dict) or not files:
            return False
        root = folder.resolve()
        for name, size in files.items():
            path = (root / name).resolve()
            if root not in path.parents or not path.is_file() or path.stat().st_size != size:
                return False
        return True
    except (OSError, RuntimeError, ValueError, TypeError):
        return False


def stage_args(settings: dict, base: list[str], n_jobs: int, gpu: bool = True) -> list[str]:
    """Nextflow's stage arguments: the cleaning step's settings when the
    recipe has it, else the bench's usual ones. Without a graphics card in the
    job (no Kilosort step) the stages run on the CPU."""
    out = [a for a in base if not a.startswith("--preprocessing_args")]
    if not gpu:
        out = ["cpu" if a == "cuda" else a for a in out]
    clean = settings.get("clean.nextflow")
    if clean:
        out.insert(0, f"--preprocessing_args=--motion {clean['motion']} --denoising {clean['denoising']} "
                      f"--filter-type {clean['filter_type']}")
    else:
        out[:0] = [a for a in base if a.startswith("--preprocessing_args")]
    return [*out, "--n_jobs", str(max(1, n_jobs))]


def spec(*, project: str, date: str, unit: str, rel: str, well: str | None, recipe: dict,
         cpus: int, mem_gb: int, ks4_image: str, base_stage_args: list[str],
         ks4_params: str = "scripts/params_no_motion.json",
         import_producer: str = "MEA Orchestration (MEA-Analysis)") -> dict:
    """What one well's job does: the recipe (as it was when queued) and its
    plan (recipes.plan: its phases in order)."""
    plan = recipes.plan(recipe)
    settings = recipe["settings"]
    nf_batch = (settings.get("spikes.nextflow_ks4") or {}).get("batch_size")
    out = {"project": project, "date": date, "run_id": unit, "unit": unit, "folder": recipe["folder"],
           "recipe": recipes.snapshot(recipe), "plan": plan,
           "recordings": [{"rel": rel, "wells": [well] if well else None}]}
    if plan["nextflow"]:
        out.update(stage_args=stage_args(settings, base_stage_args, cpus // 2, plan["gpu"]),
                   ks4={"params": ks4_params, "batch_size": nf_batch},
                   science={"container_images": {"ks4": ks4_image},
                            "process_resources": nextflow_lane.resources(cpus, mem_gb)})
    if plan["dispatch"] == "raw":
        out["job_dispatch"] = RAW_DISPATCH
    if plan["imports"]:
        out["import_producer"] = import_producer
    if plan["standard"]:
        std = recipe["settings"]
        out["standard"] = {
            "well": well or "well000", "rec": "rec0000", "n_jobs": max(1, cpus),
            "batch_size": (std.get("spikes.standard_ks4") or {}).get("batch_size"),
            "merge_units": bool((std.get("tidy.standard") or {}).get("merge_units")),
            "curation": bool((std.get("reports.standard") or {"curation": True}).get("curation", True)),
            "raster_sort": (std.get("reports.standard") or {}).get("raster_sort") or "none"}
    return out


# Run with the computer's analysis Python (MEA-Analysis's own): one
# MEA-Analysis phase of the plan, from what came before it (the Maxwell file,
# Nextflow's NWB or a Nextflow bundle). MEAPipeline is used as MEA-Analysis
# defines it; only where its recording comes from is chosen here. A phase
# before Nextflow saves what Nextflow takes next, in W/outside/: raw (its
# reading of the well, with raw-units.json), recording, sorting, tidied
# (analyzer/ and curation.json) or report.
STANDARD_STEPS = r'''
import json, re, shutil, sys
from pathlib import Path

spec = json.loads(Path(sys.argv[1]).read_text())
W, repo, index = Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
src = sys.argv[5] if len(sys.argv) > 5 else ""
sys.path.insert(0, str(repo))
import spikeinterface.full as si
from mea_analysis_routine import MEAPipeline

std = spec["standard"]
phases = spec["plan"]["phases"]
phase = phases[index]
steps, kind = phase["steps"], phase["from"]
# The first MEA-Analysis phase writes to standard/, a later one to standard-<n>/.
n = sum(1 for ph in phases[:index + 1] if ph["do"] == "standard")
out_root = W / ("standard" if n == 1 else f"standard-{n}")
rel = spec["recordings"][0]["rel"]
maxwell = W / "data" / spec["project"] / spec["date"] / rel


def say(*a):
    print("MEA-BENCH", *a, flush=True)


def one(pattern, where):
    found = sorted(Path(where).glob(pattern))
    if len(found) != 1:
        say(f"expected one {pattern} in {where}, found {len(found)}")
        sys.exit(2)
    return found[0]


def nwb_file(where):
    """The converter's NWB file for this well (ecephys_session/output.nwb)."""
    found = sorted(Path(where).rglob("*.nwb"))
    named = [f for f in found if f.name == "output.nwb"] or found
    if len(named) != 1:
        say(f"expected one NWB file under {where}, found {len(named)}")
        sys.exit(2)
    return named[0]


def nf_recording(bundle):
    data = Path(bundle) / "data"
    return si.load(one("binary_*.json", data), base_folder=data)


def maxwell_names(rec):
    """Nextflow's NWB names a channel "ch<N> elec<M>"; the Maxwell file, and so
    every MEA Orchestration result, calls it "<N>". Same names, comparable results."""
    found = [re.fullmatch(r"ch(\d+) elec(\d+)", str(c)) for c in rec.get_channel_ids()]
    if not all(found):
        return rec
    return rec.rename_channels(new_channel_ids=[m.group(1) for m in found])


class BenchPipeline(MEAPipeline):
    """MEA-Analysis's pipeline, reading Nextflow's NWB when the recipe made one."""

    def _load_recording_file(self):
        if kind == "nwb":
            return maxwell_names(si.read_nwb_recording(str(nwb_file(src))))
        return super()._load_recording_file()


def plain(value):
    return value.item() if hasattr(value, "item") else value


def export_raw(p):
    """MEA-Analysis's reading of the well, as its run_preprocessing starts (the
    Maxwell reader; unsigned samples made signed), for Nextflow's dispatcher:
    traces.raw, probe.json and spikeinterface_info.json (custom_lane.RAW_DISPATCH)."""
    from probeinterface import write_probeinterface
    rec = p._load_recording_file()
    if rec.get_dtype().kind == "u":
        rec = si.unsigned_to_signed(rec)
    raw = W / "outside" / "raw"
    raw.mkdir(parents=True)
    si.write_binary_recording(rec, file_paths=[raw / "traces.raw"], dtype=rec.get_dtype(), n_jobs=std["n_jobs"])
    write_probeinterface(raw / "probe.json", rec.get_probegroup())
    here = "../data/ecephys_session"           # as the dispatcher sees this folder
    (raw / "spikeinterface_info.json").write_text(json.dumps({
        "reader_type": "binary",
        "reader_kwargs": {"file_paths": [f"{here}/traces.raw"], "sampling_frequency": rec.get_sampling_frequency(),
                          "num_channels": rec.get_num_channels(), "dtype": str(rec.get_dtype()),
                          "channel_ids": [str(c) for c in rec.get_channel_ids()],
                          "gain_to_uV": [float(g) for g in rec.get_channel_gains()],
                          "offset_to_uV": [float(o) for o in rec.get_channel_offsets()], "is_filtered": False},
        "probe_paths": f"{here}/probe.json"}, indent=1))
    (W / "outside" / "raw-units.json").write_text(json.dumps([{
        "input": str(W / "outside" / "raw"),
        "metadata": {"unit_id": spec["unit"], "recording_read_by": "MEA Orchestration (MEA-Analysis)"}}]))
    say("the well as MEA-Analysis reads it, saved for Nextflow:", W / "outside" / "raw")


def curation(p):
    """MEA-Analysis's curation of its units as its reports apply it (quality
    thresholds, then duplicates), or every unit when curation is off."""
    metrics = p.analyzer.get_extension("quality_metrics").get_data()
    if not std["curation"]:
        return {"kept": [plain(u) for u in metrics.index], "rule": "MEA-Analysis, curation off: every unit"}
    clean, log = p._apply_curation_logic(metrics, None)
    rule = "MEA-Analysis's quality thresholds"
    if hasattr(p, "_remove_duplicate_units"):
        clean, log = p._remove_duplicate_units(clean, log, None)
        rule += " and duplicate check"
    return {"kept": [plain(u) for u in clean.index], "rule": rule}


def export(p):
    """What the imports after this phase take: copies, so MEA-Analysis's own clean-up cannot touch them."""
    out = W / "outside"
    if "recording" in phase["export"]:
        p.recording.save(folder=out / "recording", n_jobs=std["n_jobs"])
        say("cleaned recording saved for Nextflow's import:", out / "recording")
    if "sorting" in phase["export"]:
        p.sorting.save(folder=out / "sorting")
        log = p.output_dir / "sorter_output" / "spikeinterface_log.json"
        if log.is_file():
            shutil.copy(log, out / "sorting" / "spikeinterface_log.json")
        else:
            (out / "sorting" / "spikeinterface_log.json").write_text(json.dumps(
                {"sorter_name": p.sorter, "error": False, "run_time": 0.0}))
        say("sorting saved for Nextflow's import:", out / "sorting")
    if "tidied" in phase["export"]:
        shutil.copytree(p.analyzer.folder, out / "tidied" / "analyzer")
        (out / "tidied" / "curation.json").write_text(json.dumps(curation(p), indent=1))
        say("tidied units and their curation saved for Nextflow's import:", out / "tidied")
    if "report" in phase["export"]:
        (out / "report").mkdir(parents=True)
        for f in sorted(p.output_dir.iterdir()):
            if f.is_file():
                shutil.copy2(f, out / "report" / f.name)
        say("reports saved for Nextflow's import:", out / "report")


options = {}
if kind in ("prepared", "sorted", "analyzed"):
    # Nextflow cleaned the signal: MEA-Analysis takes its recording as it is
    # (with Maxwell's channel names when MEA-Analysis finds the spikes itself;
    # Nextflow's sorting and analyzer keep the names they were made with, and
    # so do units tidied here for Nextflow, whose NWB export finds each unit's
    # channels by its own names).
    rec = nf_recording(src)
    renamed = kind == "prepared" and "tidied" not in phase["export"]
    options = {"preprocessed_recording": maxwell_names(rec) if renamed else rec, "skip_preprocessing": True}
sorter_kwargs = {"batch_size": int(std["batch_size"])} if std.get("batch_size") else None
p = BenchPipeline(file_path=str(maxwell), stream_id=std["well"], recording_num=std["rec"],
                  output_root=str(out_root), verbose=True, cleanup=True,
                  n_jobs=std["n_jobs"], sorter_kwargs=sorter_kwargs,
                  um_kwargs={"merge_units": std["merge_units"]}, option_kwargs=options)
say("MEA Orchestration steps:", ", ".join(f"{k}={v}" for k, v in steps.items()), "from", kind)
if "raw" in phase["export"]:
    export_raw(p)
if not set(steps) - {"prepare"}:
    say("MEA Orchestration steps done")
    sys.exit(0)
p._write_processing_info(used_spike_sorting=steps.get("spikes") == "standard_ks4" or kind in ("sorted", "analyzed"),
                         reanalyze_bursts=False, extract_rawsortedspikes=False)
p.run_preprocessing()
say("recording:", p.recording.get_num_channels(), "channels,", p.recording.get_num_samples(), "samples")

if steps.get("spikes") == "standard_detect":
    ids = p._spike_detection_only()
    p._run_burst_analysis(ids, raster_sort=std["raster_sort"])
    p.cleanup()
    say("spikes per electrode and network bursts done")
    sys.exit(0)

if steps.get("spikes") == "standard_ks4":
    p.run_sorting()
elif kind in ("sorted", "analyzed"):
    p.sorting = si.load(one("spikesorted_*", Path(src) / "data"))
if p.sorting is not None:
    say("units:", p.sorting.get_num_units())

if steps.get("tidy") == "standard":
    p.run_optional_merge_phase()
    p.run_analyzer()
elif kind == "analyzed":
    # Nextflow's analyzer has everything MEA-Analysis's reports read except
    # waveforms, which they plot: computed here, in the scratch copy. Its
    # metric tables were pickled under NumPy 2, where numpy.core is called
    # numpy._core: MEA-Analysis's NumPy 1 reads them under that name. NumPy
    # 1.26 has a partial numpy._core (no numeric), so each missing name is
    # filled in from numpy.core.
    import importlib, numpy.core
    try:
        importlib.import_module("numpy._core")
    except ImportError:
        sys.modules["numpy._core"] = numpy.core
    for name in ("numeric", "multiarray", "_multiarray_umath", "umath", "fromnumeric", "records", "_internal"):
        try:
            importlib.import_module(f"numpy._core.{name}")
        except ImportError:
            try:
                sys.modules[f"numpy._core.{name}"] = importlib.import_module(f"numpy.core.{name}")
            except ImportError:
                pass
    p.analyzer = si.load_sorting_analyzer(one("postprocessed_*.zarr", Path(src) / "data"))
    if not p.analyzer.has_recording():
        p.analyzer.set_temporary_recording(p.recording)
    if not p.analyzer.has_extension("waveforms"):
        p.analyzer.compute("waveforms", ms_before=1.0, ms_after=2.0, n_jobs=std["n_jobs"])
    p.sorting = p.analyzer.sorting

if steps.get("reports") == "standard":
    p.generate_reports(None, not std["curation"], False, raster_sort=std["raster_sort"])
export(p)
p.cleanup()
say("MEA Orchestration steps done")
'''

# The well's files and sizes, for done.json.
MANIFEST = r'''
import json, os, sys
root, unit = sys.argv[1], sys.argv[2]
files = {}
for d, _, names in os.walk(root):
    for n in names:
        p = os.path.join(d, n)
        rel = os.path.relpath(p, root)
        if rel != "done.json" and not os.path.islink(p):
            files[rel] = os.path.getsize(p)
with open(os.path.join(root, "done.json.tmp"), "w") as fh:
    json.dump({"unit": unit, "files": files}, fh, indent=1)
os.replace(os.path.join(root, "done.json.tmp"), os.path.join(root, "done.json"))
print("MEA-BENCH done.json:", len(files), "files")
'''


def write_lane_files(out: Path, *, job_spec: dict, scratch_root: str, token: str,
                     nextflow_root: str, need_mib: int, wait_s: int) -> None:
    """The job's inputs in its shared folder; the job copies .lane/ to scratch."""
    w = PurePosixPath(scratch_root) / token
    lane = out / ".lane"
    lane.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(job_spec, indent=2))
    (lane / "prepare.py").write_text(nextflow_lane.PREPARE)
    (lane / "gpu_wait.sh").write_text(nextflow_lane.GPU_WAIT)
    (lane / "conversion.config").write_text(nextflow_lane.CONVERSION_CONFIG)
    (lane / "standard_steps.py").write_text(STANDARD_STEPS)
    (lane / "manifest.py").write_text(MANIFEST)
    (lane / "need.txt").write_text(f"{int(need_mib)} {int(wait_s)}\n")
    (lane / "producer.txt").write_text(job_spec.get("import_producer") or "")
    (lane / "bench.config").write_text(nextflow_lane.bench_config(
        nextflow_root=nextflow_root, gpu_wait=str(w / ".lane" / "gpu_wait.sh"),
        need_mib=need_mib, wait_s=wait_s, log=str(w / "lane.log")))


def job_script(*, token: str, project: str, date: str, unit: str, folder: str, plan: dict,
               nodes: list[dict], nas_rel: str, rel: str, scratch_root: str, results_root: str,
               nextflow_root: str, hdf5_plugin_path: str, heartbeat_s: int = 600) -> str:
    """The batch script for one well of a custom pipeline. Reads spec.json and
    .lane/ from its shared folder (write_lane_files). Every value is quoted for bash."""
    for p in (scratch_root, results_root, nextflow_root):
        if not p.startswith("/") or len(PurePosixPath(p).parts) < 3:
            raise ValueError(f"{p} is not a safe folder for cluster jobs")
    if token in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", token):
        raise ValueError(f"bad job token {token!r}")
    for part in (project, date, unit, folder):
        if not part or part in (".", "..") or any(c in part for c in "/\n\r"):
            raise ValueError("Invalid project, date, well or recipe name")
    if any(PurePosixPath(r).is_absolute() or ".." in PurePosixPath(r).parts for r in (nas_rel, rel)):
        raise ValueError("Recordings must be inside the input folder")
    if any(st not in recipes.STAGE_KIND for st in plan["stages"]):
        raise ValueError("unknown Nextflow stage")
    cases = "".join(
        f"  {_q(n['node'])}) PY={_q(n['python'])}; REPO={_q(n['mea_repo'])}; NAS={_q(n['nas'])} ;;\n"
        for n in nodes)
    nf_setup = f"""source {_q(str(PurePosixPath(nextflow_root) / "mea_env.sh"))} || {{ echo "MEA-BENCH: no Nextflow setup"; finish {EXIT_NO_NEXTFLOW}; }}
command -v nextflow >/dev/null || {{ echo "MEA-BENCH: nextflow not found"; finish {EXIT_NO_NEXTFLOW}; }}
""" if plan["nextflow"] else ""
    body = ""
    if plan["nextflow"]:
        body += f"""
"$PY" "$W/.lane/prepare.py" "$W/spec.json" "$W/data/$P/$D" "$W/conversion" "$MEA_REPO"
case $? in 0) ;; 3) finish {EXIT_NO_WELLS} ;; *) finish {EXIT_SETUP} ;; esac
mapfile -t STAGE_ARGS < <("$PY" -c 'import json,sys; print("\\n".join(json.load(open(sys.argv[1]))["stage_args"]), end="")' "$W/spec.json")
[ -f "$W/conversion/params.json" ] && STAGE_ARGS+=(--params_file "$W/conversion/params.json")
"""
    if plan["convert"]:
        # Step 1 is Nextflow's: its stages start from its own dispatched NWB.
        body += f"""cd "$W/conversion"
run_nf conversion -C "$W/.lane/conversion.config" run "$MEA_REPO/pipeline/main_conversion.nf" \\
  -lib "$MEA_REPO/pipeline/components/maxwell-native/lib" \\
  -params-file "$W/conversion/config/conversion.json" -work-dir "$W/conversion/work"
rc=$?
echo "MEA-BENCH conversion exit=$rc"
CONVERTED="$W/conversion/results/bridge/$UNIT/convert/units.json"
UNITS="$CONVERTED"
HAND="$W/conversion/results/bridge/$UNIT/convert/units/$UNIT"
"""

    def stage(name: str, folder_: str, kind: str, units: str = '"$UNITS"', extra: str = "") -> str:
        """One main_stages.nf launch; the next one takes the bundle it published."""
        return f"""if [ $rc = 0 ]; then
  cd "$MEA_REPO"
  run_nf {name} -C "$W/.lane/bench.config" run pipeline/main_stages.nf \\
    -params-file "$W/conversion/science.json" --stage {name} --units_file {units}{extra} \\
    "${{STAGE_ARGS[@]}}" --results_path "$W/results" -work-dir "$W/work" \\
    -with-trace "$W/trace-{name}.txt" -with-report "$W/report-{name}.html" -with-timeline "$W/timeline-{name}.html"
  rc=$?
  echo "MEA-BENCH Nextflow {name} exit=$rc"
  HAND="$W/results/{folder_}/bundles/$UNIT.{kind}"
  UNITS="$W/units-after-{name}.json"
  rows "$UNITS" "$HAND" "" || rc=1
fi
"""

    n_standard = 0
    for i, ph in enumerate(plan["phases"]):
        if ph["do"] == "nextflow":
            run = ([("all", "export", "exported")] if plan["all_stages"]
                   else [(st, st, recipes.STAGE_KIND[st]) for st in ph["stages"]])
            body += "".join(stage(*r) for r in run)
        elif ph["do"] == "import":
            producer = ' --import_producer "$(cat "$W/.lane/producer.txt")"'
            for kind in ph["kinds"]:
                name, folder_, made = IMPORT_STAGE[kind]
                # import_prepared dispatches what Nextflow starts from; the others take the bundle before.
                bundle = "" if kind == "prepared" else "$HAND"
                body += f"""if [ $rc = 0 ]; then rows "$W/units-{name}.json" "{bundle}" "$W/outside/{made}" || rc=1; fi
{stage(name, folder_, kind, f'"$W/units-{name}.json"', producer)}"""
        else:
            n_standard += 1
            gpu = ""
            if ph["steps"].get("spikes") == "standard_ks4":
                gpu = """  read NEED WAIT < "$W/.lane/need.txt"
  bash "$W/.lane/gpu_wait.sh" "$NEED" "$WAIT" "$W/lane.log" || rc=75
"""
            out = "run-standard.out" if n_standard == 1 else f"run-standard-{n_standard}.out"
            if ph["from"] != "maxwell":
                # What Nextflow made, as its pipeline sealed it, before
                # MEA-Analysis's steps read (and may add to) the scratch copy.
                body += f"""if [ $rc = 0 ] && [ -d "$HAND" ] && [ ! -d "$R/nextflow/$(basename "$HAND")" ]; then
  copy_checked "$HAND" "$R/nextflow/$(basename "$HAND")" || {{ echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"; KEEP=1; finish {EXIT_COPY_RESULTS}; }}
fi
"""
            body += f"""if [ $rc = 0 ]; then
{gpu}  if [ $rc = 0 ]; then
    cd "$W"
    setsid "$PY" "$W/.lane/standard_steps.py" "$W/spec.json" "$W" "$REPO" {i} "$HAND" > "$W/{out}" 2>&1 &
    NF=$!
    tail -n +1 -f --pid="$NF" "$W/{out}" | grep --line-buffered -v '^\\s*$' &
    wait "$NF"; rc=$?; NF=""
    sleep 1
    echo "MEA-BENCH MEA Orchestration steps exit=$rc"
    [ $rc = 0 ] || rc={EXIT_STANDARD}
  fi
fi
"""
            if "raw" in ph["export"]:
                # Nextflow starts from MEA-Analysis's reading of the well.
                body += """CONVERTED="$W/outside/raw-units.json"
UNITS="$CONVERTED"
"""
    return f"""#!/bin/bash
# Custom pipeline job written by MEA Bench: {plan_line(plan)}
set -u
umask 002
TOKEN={_q(token)}; P={_q(project)}; D={_q(date)}; UNIT={_q(unit)}; FOLDER={_q(folder)}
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
SRC="$NAS"/{_q(nas_rel)}
export HDF5_PLUGIN_PATH={_q(hdf5_plugin_path)} AWS_EC2_METADATA_DISABLED=true
KEEP=1; HB=""; NF=""; rc=0; HAND=""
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
{nf_setup}# Never reuse or clear a directory belonging to an earlier run.
mkdir -- "$W" || finish {EXIT_SETUP}
KEEP=0
echo "MEA-BENCH node=$NODE job=${{SLURM_JOB_ID:-?}} cpus=${{SLURM_CPUS_PER_TASK:-?}} gpu=${{CUDA_VISIBLE_DEVICES:-none}} lane=custom recipe=$FOLDER"
mkdir -p "$W/data/$P/$D" "$W/conversion" "$W/results" "$W/standard" || finish {EXIT_SETUP}
cp -R -- "$OUT/.lane" "$W/.lane" && cp -- "$OUT/spec.json" "$W/spec.json" || finish {EXIT_SETUP}
: > "$W/lane.log"

# The recording, read from the NAS and never written there.
mkdir -p "$(dirname "$W/data/$P/$D/"{_q(rel)})" || finish {EXIT_SETUP}
cp -- "$SRC"/{_q(rel)} "$W/data/$P/$D/"{_q(rel)} || {{ echo "MEA-BENCH: could not copy $SRC/"{_q(rel)}; finish {EXIT_COPY_INPUT}; }}
echo "MEA-BENCH recording copied to $NODE:$W"
HAND="$W/data/$P/$D/"{_q(rel)}

setsid bash -c 'start=$SECONDS; while sleep "$1"; do
    echo "MEA-BENCH still running ($(( (SECONDS - start) / 60 )) min): $(grep -h "Submitted process\\|MEA-BENCH GPU\\|MEA-BENCH\\|Phase" "$2"/run-*.out "$2/lane.log" 2>/dev/null | tail -1 | cut -c1-160)"
  done' heartbeat {int(heartbeat_s)} "$W" &
HB=$!
echo "------------------------------------------------------------------------"
R="$OUT/results/$P/$D/$FOLDER/$UNIT"
# rows <file> <bundle> <import>: a units file for main_stages.nf. Without a
# bundle, the conversion's own rows (Nextflow's dispatch of its NWB).
rows() {{
  "$PY" - "$@" "$UNIT" "${{CONVERTED:-}}" <<'MEA_ROWS'
import json, sys
out, bundle, outside, unit, converted = sys.argv[1:6]
rows = json.load(open(converted)) if not bundle else [{{"input": bundle, "metadata": {{"unit_id": unit}}}}]
for row in rows:
    if outside:
        row["import"] = outside
json.dump(rows, open(out, "w"))
MEA_ROWS
}}
listing() {{ (cd "$1" && find . -type f -printf '%P %s\\n' | LC_ALL=C sort); }}
copy_checked() {{  # <from dir> <to dir>
  mkdir -p "$2" && rsync -a "$1/" "$2/" && [ "$(listing "$1")" = "$(listing "$2")" ]
}}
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
{body}cat "$W/lane.log"
[ -f "$W/.gpu-busy" ] && [ $rc != 0 ] && rc={EXIT_GPU_BUSY}
[ $rc = 75 ] && rc={EXIT_GPU_BUSY}
echo "------------------------------------------------------------------------"

# The well's results, logs and recipe to the shared folder; done.json only
# when everything worked; scratch goes only once the copy is checked.
mkdir -p "$R/logs" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
cp -- "$W/spec.json" "$R/recipe.json" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
for f in lane.log run-*.out *.nextflow.log trace-*.txt report-*.html timeline-*.html conversion/report.html \\
         conversion/timeline.html conversion/trace.txt; do
  for g in "$W"/$f; do
    [ -f "$g" ] || continue
    cp -- "$g" "$R/logs/$(echo "${{g#$W/}}" | tr / -)" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  done
done
if [ "$rc" != 0 ] && [ -d "$W/work" ]; then
  (
    cd "$W/work" || exit 1
    find . -type f \\( -name error.txt -o -name .command.err \\) -size +0c -print0 |
      while IFS= read -r -d '' f; do
        printf '\\n--- %s ---\\n' "$f"
        tail -c 65536 -- "$f" || exit 1
      done
  ) > "$R/logs/stage-errors.log" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
fi
if [ $rc = 0 ]; then
  if [ -d "$HAND" ] && [ ! -d "$R/nextflow/$(basename "$HAND")" ]; then
    copy_checked "$HAND" "$R/nextflow/$(basename "$HAND")" || {{ echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"; KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  fi
  for d in "$W"/standard "$W"/standard-*; do
    [ -d "$d" ] && [ -n "$(ls -A "$d")" ] || continue
    copy_checked "$d" "$R/$(basename "$d")" || {{ echo "MEA-BENCH: the results copy did not match; scratch kept at $NODE:$W"; KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  done
  "$PY" "$W/.lane/manifest.py" "$R" "$UNIT" || {{ KEEP=1; finish {EXIT_COPY_RESULTS}; }}
  echo "MEA-BENCH results copied and checked"
fi
finish "$rc"
"""


def plan_line(plan: dict) -> str:
    say = {"nextflow": lambda ph: "Nextflow " + ", ".join(ph["stages"]),
           "import": lambda ph: "Nextflow imports " + " and ".join(ph["kinds"]),
           "standard": lambda ph: "MEA Orchestration " + ", ".join(ph["steps"])}
    parts = (["Nextflow conversion"] if plan["convert"] else []) + [say[ph["do"]](ph) for ph in plan["phases"]]
    return "; ".join(parts) or "nothing"
