"""A custom pipeline's cluster job (custom_lane.job_script), run here.

A fake `nextflow` plays the converter and each stage, publishing bundles where
main_stages.nf does; a fake MEA-Analysis (mea_analysis_routine.MEAPipeline and
spikeinterface.full, found first on the job's path) records which of its
steps ran and on what. The job script itself is real: which stages it runs and
with which bundle, the MEA-Analysis steps after them, the copy back with
done.json, and what it leaves when something fails.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _path  # noqa: F401
import custom_lane
import recipes
from test_nextflow_lane import recording

FAKE_STAGED_NEXTFLOW = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
def opt(name):
    return a[a.index(name) + 1] if name in a else None
with open(os.environ["FAKE_NF_CALLS"], "a") as fh:
    fh.write(json.dumps(a) + "\n")
    if opt("--params_file"):
        fh.write(json.dumps({"params": json.loads(Path(opt("--params_file")).read_text())}) + "\n")
if any(x.endswith("main_conversion.nf") for x in a):
    conv = json.loads(Path(opt("-params-file")).read_text())
    units = [b["metadata"]["unit_id"] for b in json.loads(Path(conv["unit_bindings_file"]).read_text())]
    out = Path(conv["output_uri"]) / "bridge" / conv["run_id"] / "convert"
    for u in units:
        (out / "units" / u / "ecephys_session").mkdir(parents=True)
        (out / "units" / u / "ecephys_session" / "output.nwb").write_bytes(b"w" * 300)
    (out / "units.json").write_text(json.dumps(
        [{"input": str(out / "units" / u), "metadata": {"unit_id": u}} for u in units]))
    print("[ab/123456] Submitted process > NATIVE_CONVERSION", flush=True)
    sys.exit(0)
stage = opt("--stage")
rows = json.loads(Path(opt("--units_file")).read_text())
raw = Path(rows[0]["input"])
seen = ({"files": sorted(f.name for f in raw.iterdir()), "info": json.loads((raw / "spikeinterface_info.json").read_text()),
         "traces": (raw / "traces.raw").read_text()} if (raw / "spikeinterface_info.json").is_file() else None)
with open(os.environ["FAKE_NF_CALLS"], "a") as fh:
    fh.write(json.dumps({"stage": stage, "rows": rows, "producer": opt("--import_producer"), "raw": seen}) + "\n")
if stage.startswith("import_"):
    for row in rows:
        assert Path(row["import"]).is_dir(), row       # the outside result is there
        with open(os.environ["FAKE_NF_CALLS"], "a") as fh:
            fh.write(json.dumps({"imported": stage, "files": sorted(
                str(f.relative_to(row["import"])) for f in Path(row["import"]).rglob("*") if f.is_file())}) + "\n")
    stage = {"import_prepared": "preprocessing", "import_sorted": "sorting", "import_analyzed": "analysis",
             "import_reported": "reporting"}[stage]
if os.environ.get("FAKE_NF_FAIL_STAGE") == stage:
    print("ERROR ~ stage failed", flush=True)
    sys.exit(1)
kinds = {"preprocessing": "prepared", "sorting": "sorted", "analysis": "analyzed",
         "reporting": "reported", "export": "exported", "all": "exported"}
files = {"preprocessing": ["binary_rec.json", "preprocessed_rec/traces.raw"],
         "sorting": ["spikesorted_rec/spikes.npy"], "analysis": ["postprocessed_rec.zarr/zarr.json"],
         "reporting": ["bursts/rec/network_results.json"], "export": ["derived-nwb/rec.nwb"]}
order = ["preprocessing", "sorting", "analysis", "reporting", "export"]
upto = order if stage == "all" else order[:order.index(stage) + 1]
for row in rows:
    u = row["metadata"]["unit_id"]
    folder = "export" if stage == "all" else stage
    b = Path(opt("--results_path")) / folder / "bundles" / f"{u}.{kinds[stage]}"
    listing = {}
    for s in upto:
        for f in files[s]:
            (b / "data" / f).parent.mkdir(parents=True, exist_ok=True)
            (b / "data" / f).write_bytes(s.encode() * 10)
            listing[f] = {"bytes": len(s) * 10}
    (b / "bundle.json").write_text(json.dumps({"unit_id": u, "stage": kinds[stage], "files": listing,
                                               "from": row["input"]}))
    print(f"[cd/654321] Submitted process > {stage}:{u}", flush=True)
Path(opt("-with-trace")).write_text("task_id\tname\n")
'''

# Stands in for MEA-Analysis: its pipeline object, recording each step.
FAKE_ROUTINE = r'''
import json, os
from pathlib import Path
import spikeinterface.full as si


class MEAPipeline:
    def __init__(self, file_path, stream_id="well000", recording_num="rec0000", output_root=None,
                 checkpoint_root=None, sorter="kilosort4", docker_image=None, verbose=True, cleanup=False,
                 force_restart=False, n_jobs=None, chunk_duration=None, sorter_kwargs=None,
                 um_kwargs=None, am_kwargs=None, option_kwargs=None):
        self.file_path = Path(file_path).resolve()
        self.output_dir = Path(output_root).joinpath(*self.file_path.parts[-6:-1], stream_id)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.opts = option_kwargs or {}
        self.recording = self.sorting = self.analyzer = None
        injected = self.opts.get("preprocessed_recording")
        self.log("init", file=str(self.file_path), well=stream_id, rec=recording_num,
                 sorter_kwargs=sorter_kwargs, um_kwargs=um_kwargs, cleanup=cleanup,
                 injected=getattr(injected, "what", None), injected_path=getattr(injected, "path", None))

    def log(self, call, **kw):
        with open(self.output_dir / "calls.jsonl", "a") as fh:
            fh.write(json.dumps({"call": call, **kw}) + "\n")

    def _load_recording_file(self):
        self.log("read", file=str(self.file_path))
        return si.Obj("maxwell", self.file_path)

    def _write_processing_info(self, **kw):
        self.log("processing_info", **kw)

    def run_preprocessing(self):
        rec = self.opts.get("preprocessed_recording")
        self.recording = rec if rec is not None else self._load_recording_file()
        self.log("run_preprocessing", source=self.recording.what, path=self.recording.path,
                 names=getattr(self.recording, "renamed", None))

    def _spike_detection_only(self):
        self.log("spike_detection", on=self.recording.what)
        (self.output_dir / "spike_times.npy").write_bytes(b"s" * 20)
        return ["e1", "e2"]

    def _run_burst_analysis(self, ids_list=None, **kw):
        self.log("burst_analysis", ids=ids_list, **kw)
        (self.output_dir / "network_results.json").write_text("{}")

    sorter = "kilosort4"

    def run_sorting(self):
        self.log("run_sorting", on=self.recording.what)
        (self.output_dir / "sorter_output").mkdir(exist_ok=True)
        (self.output_dir / "sorter_output" / "spikeinterface_log.json").write_text('{"sorter_name": "kilosort4"}')
        self.sorting = si.Obj("standard_sorting", "")

    def run_optional_merge_phase(self):
        self.log("merge", sorting=self.sorting.what)

    def run_analyzer(self):
        self.log("analyzer", sorting=self.sorting.what, recording=self.recording.what)
        folder = self.output_dir / "analyzer_output"
        folder.mkdir()
        (folder / "sorting_analyzer.json").write_text("{}")
        self.analyzer = si.Obj("standard_analyzer", folder)

    def _apply_curation_logic(self, metrics, thresholds):
        self.log("curation", thresholds=thresholds)
        return si.Table(metrics.index[1:]), si.Table([metrics.index[0]])

    def _remove_duplicate_units(self, metrics, log, thresholds):
        self.log("duplicates")
        return si.Table(metrics.index[1:]), log

    def generate_reports(self, thresholds=None, no_curation=False, export_phy=False, **kw):
        if os.environ.get("FAKE_STD_FAIL"):
            raise RuntimeError("reports failed")
        self.log("reports", analyzer=self.analyzer.what, no_curation=no_curation, **kw)
        (self.output_dir / "network_results.json").write_text("{}")
        (self.output_dir / "spike_times.npy").write_bytes(b"t" * 20)

    def cleanup(self):
        self.log("cleanup")
'''

FAKE_SI = r'''
from pathlib import Path


class Table:
    def __init__(self, index):
        self.index = list(index)

    def get_data(self):
        return self


class Kind:
    def __init__(self, kind):
        self.kind = kind

    def __str__(self):
        return "int16"


class Obj:
    def __init__(self, what, path):
        self.what, self.path = what, str(path)
        self.folder = self.path
        self.extensions = {"quality_metrics"}

    def get_dtype(self):
        return Kind("u" if self.what == "maxwell" else "i")

    def get_sampling_frequency(self):
        return 20000.0

    def get_channel_gains(self):
        return [6.3, 6.3]

    def get_channel_offsets(self):
        return [0.0, 0.0]

    def get_probegroup(self):
        return {"probes": [self.what]}

    def get_extension(self, name):
        return Table([1, 2, 3])

    def get_num_channels(self):
        return 4

    def get_channel_ids(self):
        # Nextflow's NWB names its channels "ch<N> elec<M>".
        return ["ch0 elec11", "ch1 elec12"] if self.what in ("nwb", "nf_recording") else ["0", "1"]

    def rename_channels(self, new_channel_ids):
        self.renamed = list(new_channel_ids)
        return self

    def get_num_samples(self):
        return 100

    def get_num_units(self):
        return 3

    def has_recording(self):
        return True

    def has_extension(self, name):
        return name in self.extensions

    def save(self, folder, **kw):
        Path(folder).mkdir(parents=True)
        (Path(folder) / "saved.txt").write_text(self.what)
        return self

    def compute(self, name, **kw):
        self.extensions.add(name)
        Path(self.path, f"{name}.computed").write_text("x")

    @property
    def sorting(self):
        return Obj("nf_sorting_of_analyzer", self.path)


def write_binary_recording(rec, file_paths, dtype, n_jobs):
    Path(file_paths[0]).write_text(rec.what)


def unsigned_to_signed(rec):
    return Obj("signed " + rec.what, rec.path)


def load(path, base_folder=None):
    name = Path(path).name
    what = "nf_recording" if name.startswith("binary_") else "nf_sorting" if name.startswith("spikesorted_") else "?"
    return Obj(what, path)


def read_nwb_recording(path):
    return Obj("nwb", path)


def load_sorting_analyzer(path, **kw):
    return Obj("nf_analyzer", path)
'''


FAKE_PROBEINTERFACE = r'''
import json


def write_probeinterface(path, probegroup):
    open(path, "w").write(json.dumps(probegroup))
'''


class CustomJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.nas = self.root / "nas"
        self.date = self.nas / "raw" / "P" / "P" / "260901"
        self.rel = "M07037/Network/000011/data.raw.h5"
        recording(self.date / self.rel, ["well000", "well001"])
        self.scratch = self.root / "scratch" / "mea-bench"
        self.scratch.mkdir(parents=True)
        self.shared = self.root / "shared" / "mea-bench"
        bin_ = self.root / "bin"
        bin_.mkdir()
        (bin_ / "hostname").write_text("#!/bin/sh\necho node-a\n")
        (bin_ / "nextflow").write_text(FAKE_STAGED_NEXTFLOW.replace("/usr/bin/env python3", sys.executable))
        (bin_ / "nvidia-smi").write_text('#!/bin/sh\necho "${FAKE_GPU_FREE:-20000}"\n')
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.nf_root = self.root / "cluster" / "nextflow"
        (self.nf_root / "repo" / "pipeline").mkdir(parents=True)
        (self.nf_root / "repo" / "scripts").mkdir()
        (self.nf_root / "repo" / "scripts" / "params_no_motion.json").write_text(json.dumps(
            {"spikesorting": {"kilosort4": {"sorter": {"batch_size": 60000}}}}))
        (self.nf_root / "mea_env.sh").write_text(
            f'export MEA_REPO={self.nf_root / "repo"}\nexport PATH={bin_}:$PATH\n')
        # The computer's MEA-Analysis: the fake pipeline, and a fake
        # SpikeInterface found before any real one.
        self.repo = self.root / "MEA-Analysis"
        (self.repo / "spikeinterface").mkdir(parents=True)
        (self.repo / "mea_analysis_routine.py").write_text(FAKE_ROUTINE)
        (self.repo / "spikeinterface" / "__init__.py").write_text("")
        (self.repo / "spikeinterface" / "full.py").write_text(FAKE_SI)
        (self.repo / "probeinterface.py").write_text(FAKE_PROBEINTERFACE)
        self.calls = self.root / "calls.jsonl"
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SLURM_JOB_ID": "7",
                    "SLURM_CPUS_PER_TASK": "16", "FAKE_NF_CALLS": str(self.calls)}
        for k in ("FAKE_NF_FAIL_STAGE", "FAKE_STD_FAIL", "FAKE_GPU_FREE"):
            self.env.pop(k, None)
        self.before = sorted((str(p), p.stat().st_mtime_ns) for p in self.nas.rglob("*"))

    UNIT = "P_260901_M07037_000011_well001"

    def recipe(self, import_ready=False, **steps):
        s = {**recipes.DEFAULT_STEPS, **steps}
        self.assertEqual(recipes.problems(s, import_ready), [])
        r = {"id": "r1", "name": "Test mix", "steps": s, "settings": recipes.default_settings(s)}
        r["folder"] = recipes.folder_name(r)
        r["summary"] = recipes.summary(s)
        return r

    def job(self, recipe, token="P-260901-cpabc"):
        out = self.shared / token
        out.mkdir(parents=True)
        spec = custom_lane.spec(project="P", date="260901", unit=self.UNIT, rel=self.rel, well="well001",
                                recipe=recipe, cpus=16, mem_gb=32, ks4_image="/images/ks4.sif",
                                base_stage_args=["--preprocessing_args=--motion skip --denoising cmr",
                                                 "--torch_device", "cuda"])
        custom_lane.write_lane_files(out, job_spec=spec, scratch_root=str(self.scratch), token=token,
                                     nextflow_root=str(self.nf_root), need_mib=12288, wait_s=5)
        script = custom_lane.job_script(
            token=token, project="P", date="260901", unit=self.UNIT, folder=recipe["folder"],
            plan=spec["plan"], nodes=[{"node": "node-a", "python": sys.executable, "mea_repo": str(self.repo),
                                       "nas": str(self.nas)}],
            nas_rel="raw/P/P/260901", rel=self.rel, scratch_root=str(self.scratch),
            results_root=str(self.shared), nextflow_root=str(self.nf_root),
            hdf5_plugin_path="/usr/local/hdf5/lib/plugin")
        return out, script

    def run_job(self, script, **env):
        return subprocess.run(["bash", "-c", script], env={**self.env, **env}, capture_output=True,
                              text=True, timeout=120)

    def nf_calls(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def results(self, out, recipe):
        return out / "results" / "P" / "260901" / recipe["folder"] / self.UNIT

    def std_calls(self, res):
        f = res / "standard" / "P" / "260901" / "M07037" / "Network" / "000011" / "well001" / "calls.jsonl"
        return [json.loads(line) for line in f.read_text().splitlines()]

    def assert_nas_untouched(self):
        self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in self.nas.rglob("*")), self.before)

    def test_nextflow_sorts_then_mea_orchestration_tidies_and_reports(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="nextflow_ks4", tidy="standard",
                        reports="standard")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.nf_calls()
        stages = [c["stage"] for c in calls if isinstance(c, dict) and "stage" in c]
        self.assertEqual(stages, ["preprocessing", "sorting"])
        # Sorting took the bundle preprocessing published.
        sorting = next(c for c in calls if isinstance(c, dict) and c.get("stage") == "sorting")
        self.assertTrue(sorting["rows"][0]["input"].endswith(f"preprocessing/bundles/{self.UNIT}.prepared"))
        self.assertEqual(sorting["rows"][0]["metadata"], {"unit_id": self.UNIT})
        args = next(c for c in calls if isinstance(c, list) and "--stage" in c and "sorting" in c)
        self.assertIn("--preprocessing_args=--motion skip --denoising cmr --filter-type highpass", args)
        res = self.results(out, r)
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.sorted" / "bundle.json").is_file())
        self.assertFalse((res / "nextflow" / f"{self.UNIT}.sorted" / "data" / "waveforms.computed").exists())
        std = self.std_calls(res)
        names = [c["call"] for c in std]
        self.assertEqual(names, ["init", "processing_info", "run_preprocessing", "merge", "analyzer",
                                 "reports", "cleanup"])
        self.assertEqual(std[0]["injected"], "nf_recording", "MEA-Analysis takes Nextflow's cleaned recording")
        self.assertEqual(std[3]["sorting"], "nf_sorting")
        self.assertEqual(json.loads((res / "recipe.json").read_text())["recipe"]["name"], "Test mix")
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))
        self.assertIn("results copied and checked", p.stdout)
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")
        self.assert_nas_untouched()

    def test_mea_orchestration_reports_on_nextflows_tidied_units_and_its_bundle_stays_sealed(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="nextflow_ks4", tidy="nextflow",
                        reports="standard")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        res = self.results(out, r)
        bundle = res / "nextflow" / f"{self.UNIT}.analyzed"
        self.assertTrue((bundle / "bundle.json").is_file())
        # The waveforms MEA-Analysis plots were added to the scratch copy only.
        self.assertEqual(list(bundle.rglob("*.computed")), [])
        std = self.std_calls(res)
        self.assertEqual([c["call"] for c in std], ["init", "processing_info", "run_preprocessing", "reports",
                                                    "cleanup"])
        self.assertEqual(std[3]["analyzer"], "nf_analyzer")
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_every_step_mea_orchestration_runs_no_nextflow(self):
        r = self.recipe()
        out, script = self.job(r)
        self.assertNotIn("mea_env.sh", script)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.nf_calls(), [])
        res = self.results(out, r)
        std = self.std_calls(res)
        self.assertEqual([c["call"] for c in std], ["init", "processing_info", "read", "run_preprocessing",
                                                    "spike_detection", "burst_analysis", "cleanup"])
        self.assertEqual(next(c for c in std if c["call"] == "run_preprocessing")["source"], "maxwell")
        self.assertTrue(std[0]["file"].endswith("/P/260901/M07037/Network/000011/data.raw.h5"),
                        "named as MEA-Analysis names a date's results")
        self.assertFalse((res / "nextflow").exists())
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))
        self.assert_nas_untouched()

    def test_nextflows_nwb_cleaned_by_mea_orchestration(self):
        r = self.recipe(prepare="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c for c in self.nf_calls() if isinstance(c, dict) and "stage" in c], [], "conversion only")
        res = self.results(out, r)
        std = self.std_calls(res)
        self.assertEqual(std[2]["source"], "nwb")
        self.assertTrue(std[2]["path"].endswith("output.nwb"))
        self.assertEqual(std[2]["names"], ["0", "1"], "Maxwell's channel names, as in every standard result")
        self.assertTrue((res / "nextflow" / self.UNIT / "ecephys_session" / "output.nwb").is_file())

    def test_every_step_nextflow_runs_all_stages_at_once(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="nextflow_ks4", tidy="nextflow",
                        reports="nextflow", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c["stage"] for c in self.nf_calls() if isinstance(c, dict) and "stage" in c], ["all"])
        res = self.results(out, r)
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.exported" / "bundle.json").is_file())
        self.assertFalse((res / "standard").exists())
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_mea_orchestration_kilosort_waits_for_the_graphics_card(self):
        r = self.recipe(spikes="standard_ks4", tidy="standard")
        out, script = self.job(r)
        p = self.run_job(script, FAKE_GPU_FREE="100")
        self.assertEqual(p.returncode, custom_lane.EXIT_GPU_BUSY, p.stdout + p.stderr)
        res = self.results(out, r)
        self.assertFalse((res / "done.json").exists())
        self.assertFalse((res / "standard").exists(), "MEA-Analysis never started")
        p = subprocess.run(["bash", "-c", self.job(r, token="P-260901-cpdef")[1]], env=self.env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        std = self.std_calls(self.results(self.shared / "P-260901-cpdef", r))
        self.assertIn("run_sorting", [c["call"] for c in std])

    def test_a_failed_nextflow_stage_stops_before_mea_orchestration_and_keeps_its_logs(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="nextflow_ks4", tidy="standard",
                        reports="standard")
        out, script = self.job(r)
        p = self.run_job(script, FAKE_NF_FAIL_STAGE="sorting")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        res = self.results(out, r)
        self.assertFalse((res / "done.json").exists())
        self.assertFalse((res / "standard").exists())
        self.assertTrue((res / "logs" / "run-sorting.out").is_file())
        self.assertFalse(custom_lane.complete_unit(res, self.UNIT))

    def test_mea_orchestration_failing_is_its_own_exit_code(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="nextflow_ks4", tidy="standard",
                        reports="standard")
        out, script = self.job(r)
        p = self.run_job(script, FAKE_STD_FAIL="1")
        self.assertEqual(p.returncode, custom_lane.EXIT_STANDARD, p.stdout + p.stderr)
        res = self.results(out, r)
        self.assertIn("reports failed", (res / "logs" / "run-standard.out").read_text())
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.sorted" / "bundle.json").is_file(),
                        "Nextflow's part is kept")
        self.assertFalse(custom_lane.complete_unit(res, self.UNIT))

    def test_without_a_kilosort_step_nextflow_runs_on_the_cpu(self):
        r = self.recipe(prepare="nextflow", clean="nextflow", spikes="standard_detect")
        out, script = self.job(r)
        spec = json.loads((out / "spec.json").read_text())
        self.assertFalse(spec["plan"]["gpu"])
        self.assertIn("cpu", spec["stage_args"])
        self.assertNotIn("cuda", spec["stage_args"])
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        std = self.std_calls(self.results(out, r))
        self.assertEqual(std[2]["source"], "nf_recording")
        self.assertEqual(std[2]["names"], ["0", "1"])
        self.assertEqual(std[3]["call"], "spike_detection")

    def test_mea_orchestration_cleans_then_nextflow_imports_and_sorts(self):
        r = self.recipe(import_ready=True, prepare="standard", clean="standard", spikes="nextflow_ks4",
                        tidy="nextflow", reports="standard")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = [c for c in self.nf_calls() if isinstance(c, dict) and "stage" in c]
        self.assertEqual([c["stage"] for c in calls], ["import_prepared", "sorting", "analysis"])
        imp = calls[0]
        self.assertTrue(imp["rows"][0]["input"].endswith("/outside/raw"), "from MEA-Analysis's reading of the well")
        self.assertEqual(imp["rows"][0]["metadata"]["recording_read_by"], "MEA Orchestration (MEA-Analysis)")
        self.assertFalse(any(isinstance(c, list) and any(x.endswith("main_conversion.nf") for x in c)
                             for c in self.nf_calls()), "no NWB conversion")
        self.assertTrue(imp["rows"][0]["import"].endswith("/outside/recording"))
        self.assertEqual(imp["producer"], "MEA Orchestration (MEA-Analysis)")
        self.assertTrue(calls[1]["rows"][0]["input"].endswith(f"preprocessing/bundles/{self.UNIT}.prepared"))
        res = self.results(out, r)
        first = self.std_calls(res)
        self.assertEqual(next(c for c in first if c["call"] == "run_preprocessing")["source"], "maxwell",
                         "MEA-Analysis read the Maxwell file")
        self.assertEqual(sorted(x.name for x in (res / "nextflow").iterdir()), [f"{self.UNIT}.analyzed"],
                         "Nextflow's NWB is not kept when the recipe read the Maxwell file")
        second = [json.loads(line) for line in next((res / "standard-2").rglob("calls.jsonl")).read_text().splitlines()]
        self.assertEqual([c["call"] for c in second], ["init", "processing_info", "run_preprocessing", "reports", "cleanup"])
        self.assertEqual(second[3]["analyzer"], "nf_analyzer")
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.analyzed" / "bundle.json").is_file())
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_a_standard_kilosort_sorting_goes_to_nextflow_with_its_recording(self):
        r = self.recipe(import_ready=True, prepare="standard", clean="standard", spikes="standard_ks4",
                        tidy="nextflow", reports="nextflow", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = [c for c in self.nf_calls() if isinstance(c, dict) and "stage" in c]
        self.assertEqual([c["stage"] for c in calls],
                         ["import_prepared", "import_sorted", "analysis", "reporting", "export"])
        self.assertTrue(calls[1]["rows"][0]["import"].endswith("/outside/sorting"))
        self.assertTrue(calls[1]["rows"][0]["input"].endswith(f"preprocessing/bundles/{self.UNIT}.prepared"))
        res = self.results(out, r)
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.exported" / "bundle.json").is_file())
        std = self.std_calls(res)
        self.assertIn("run_sorting", [c["call"] for c in std])
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_nextflow_cleans_mea_orchestrations_reading_of_the_well(self):
        r = self.recipe(prepare="standard", clean="nextflow", spikes="nextflow_ks4", tidy="nextflow",
                        reports="nextflow", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.nf_calls()
        self.assertFalse(any(isinstance(c, list) and any(x.endswith("main_conversion.nf") for x in c) for c in calls))
        params = next(c["params"] for c in calls if isinstance(c, dict) and "params" in c)
        self.assertEqual(params["job_dispatch"], custom_lane.RAW_DISPATCH, "Nextflow's SpikeInterface loader")
        raw = next(c for c in calls if isinstance(c, dict) and c.get("stage") == "all")["raw"]
        self.assertEqual(raw["files"], ["probe.json", "spikeinterface_info.json", "traces.raw"],
                         "no SpikeInterface folder files, which the dispatch boundary refuses")
        self.assertEqual(raw["info"]["reader_type"], "binary")
        self.assertEqual(raw["info"]["reader_kwargs"]["file_paths"], ["../data/ecephys_session/traces.raw"])
        self.assertEqual(raw["traces"], "signed maxwell", "MEA-Analysis's reading, unsigned samples made signed")
        stages = [c for c in calls if isinstance(c, dict) and "stage" in c]
        self.assertEqual([c["stage"] for c in stages], ["all"])
        self.assertTrue(stages[0]["rows"][0]["input"].endswith("/outside/raw"))
        res = self.results(out, r)
        std = self.std_calls(res)
        self.assertEqual([c["call"] for c in std], ["init", "read"], "MEA-Analysis only read the well")
        self.assertIn("the well as MEA-Analysis reads it, saved for Nextflow", p.stdout)
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.exported" / "bundle.json").is_file())
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))
        self.assert_nas_untouched()

    def test_mea_orchestrations_tidied_units_go_to_nextflows_reports_and_export(self):
        r = self.recipe(import_ready=True, prepare="standard", clean="standard", spikes="standard_ks4",
                        tidy="standard", reports="nextflow", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.nf_calls()
        self.assertEqual([c["stage"] for c in calls if isinstance(c, dict) and "stage" in c],
                         ["import_prepared", "import_sorted", "import_analyzed", "reporting", "export"])
        tidied = next(c for c in calls if isinstance(c, dict) and c.get("imported") == "import_analyzed")
        self.assertEqual(tidied["files"], ["analyzer/sorting_analyzer.json", "curation.json"])
        imp = next(c for c in calls if isinstance(c, dict) and c.get("stage") == "import_analyzed")
        self.assertTrue(imp["rows"][0]["input"].endswith(f"sorting/bundles/{self.UNIT}.sorted"))
        res = self.results(out, r)
        std = [c["call"] for c in self.std_calls(res)]
        self.assertEqual(std, ["init", "read", "processing_info", "read", "run_preprocessing", "run_sorting",
                               "merge", "analyzer", "curation", "duplicates", "cleanup"],
                         "MEA-Analysis's own curation decides which units Nextflow counts as passing")
        self.assertTrue((res / "nextflow" / f"{self.UNIT}.exported" / "bundle.json").is_file())
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_mea_orchestrations_reports_go_to_nextflows_export(self):
        r = self.recipe(import_ready=True, prepare="nextflow", clean="nextflow", spikes="nextflow_ks4",
                        tidy="nextflow", reports="standard", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.nf_calls()
        self.assertEqual([c["stage"] for c in calls if isinstance(c, dict) and "stage" in c],
                         ["preprocessing", "sorting", "analysis", "import_reported", "export"])
        report = next(c for c in calls if isinstance(c, dict) and c.get("imported") == "import_reported")
        self.assertIn("network_results.json", report["files"])
        self.assertIn("spike_times.npy", report["files"])
        imp = next(c for c in calls if isinstance(c, dict) and c.get("stage") == "import_reported")
        self.assertTrue(imp["rows"][0]["input"].endswith(f"analysis/bundles/{self.UNIT}.analyzed"))
        res = self.results(out, r)
        # Nextflow's analyzed bundle, as sealed, is kept next to the export.
        self.assertEqual(sorted(x.name for x in (res / "nextflow").iterdir()),
                         [f"{self.UNIT}.analyzed", f"{self.UNIT}.exported"])
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_steps_alternate_between_the_pipelines(self):
        r = self.recipe(import_ready=True, prepare="standard", clean="nextflow", spikes="standard_ks4",
                        tidy="nextflow", reports="standard", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c["stage"] for c in self.nf_calls() if isinstance(c, dict) and "stage" in c],
                         ["preprocessing", "import_sorted", "analysis", "import_reported", "export"])
        res = self.results(out, r)
        self.assertEqual(sorted(x.name for x in res.iterdir() if x.name.startswith("standard")),
                         ["standard", "standard-2", "standard-3"])
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))

    def test_units_tidied_for_nextflow_keep_its_channel_names(self):
        # Its NWB export finds each unit's channels by Nextflow's names.
        r = self.recipe(import_ready=True, prepare="nextflow", clean="nextflow", spikes="standard_ks4",
                        tidy="standard", reports="nextflow", export="nextflow")
        out, script = self.job(r)
        p = self.run_job(script)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        std = self.std_calls(self.results(out, r))
        self.assertEqual(next(c for c in std if c["call"] == "run_preprocessing")["names"], None)
        self.assertEqual([c["stage"] for c in self.nf_calls() if isinstance(c, dict) and "stage" in c],
                         ["preprocessing", "import_sorted", "import_analyzed", "reporting", "export"])
        # Units MEA Orchestration reports on itself are named as in every standard result.
        r = self.recipe(import_ready=True, prepare="nextflow", clean="nextflow", spikes="standard_ks4",
                        tidy="standard", reports="standard")
        out, script = self.job(r, token="P-260901-cpdef")
        self.assertEqual(self.run_job(script).returncode, 0)
        std = self.std_calls(self.results(out, r))
        self.assertEqual(next(c for c in std if c["call"] == "run_preprocessing")["names"], ["0", "1"])

    def test_done_json_must_match_the_files(self):
        r = self.recipe()
        out, script = self.job(r)
        self.assertEqual(self.run_job(script).returncode, 0)
        res = self.results(out, r)
        self.assertTrue(custom_lane.complete_unit(res, self.UNIT))
        self.assertFalse(custom_lane.complete_unit(res, "another_well"))
        f = next(res.rglob("network_results.json"))
        f.write_text("{changed}")
        self.assertFalse(custom_lane.complete_unit(res, self.UNIT))

    def test_names_that_could_escape_are_refused(self):
        r = self.recipe()
        plan = recipes.plan(r)
        kw = dict(token="t", project="P", date="260901", unit="u", folder="f", plan=plan,
                  nodes=[{"node": "node-a", "python": "p", "mea_repo": "/r", "nas": "/n"}], nas_rel="raw/P",
                  rel="M/Network/1/data.raw.h5", scratch_root="/mnt/s/x", results_root="/mnt/r/x",
                  nextflow_root="/mnt/n/x", hdf5_plugin_path="/h")
        custom_lane.job_script(**kw)
        for bad in ({"folder": "../x"}, {"unit": "a/b"}, {"rel": "../../etc/passwd"}, {"token": "a b"},
                    {"scratch_root": "/tmp"}):
            with self.assertRaises(ValueError):
                custom_lane.job_script(**{**kw, **bad})


if __name__ == "__main__":
    unittest.main()
