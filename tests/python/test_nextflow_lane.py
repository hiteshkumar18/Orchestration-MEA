"""The Nextflow lane's job script (nextflow_lane.py), run here with stand-ins.

A fake `nextflow` plays the converter and the stages from the files they
read: conversion writes units.json for the unit bindings it was given; the
stages write one `<unit>.exported` bundle per unit. Everything else is real:
copying the recordings, listing their wells with h5py, the converter's input
files, the heartbeat, the copy to the shared folder and its check, deleting
scratch, a stop, and the GPU wait before Kilosort4.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import h5py

import _path  # noqa: F401
import nextflow_lane

FAKE_NEXTFLOW = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
a = sys.argv[1:]
def opt(name):
    return a[a.index(name) + 1] if name in a else None
with open(os.environ["FAKE_NF_CALLS"], "a") as fh:
    fh.write(json.dumps(a) + "\n")
if any(x.endswith("main_conversion.nf") for x in a):
    conv = json.loads(Path(opt("-params-file")).read_text())
    units = [b["metadata"]["unit_id"] for b in json.loads(Path(conv["unit_bindings_file"]).read_text())]
    out = Path(conv["output_uri"]) / "bridge" / conv["run_id"] / "convert"
    out.mkdir(parents=True)
    (out / "units.json").write_text(json.dumps(units))
    print("[ab/123456] Submitted process > NATIVE_CONVERSION", flush=True)
    sys.exit(int(os.environ.get("FAKE_NF_CONVERSION_RC", "0")))
units = json.loads(Path(opt("--units_file")).read_text())
print("[cd/654321] Submitted process > MEA_PREPROCESSING:job_dispatch", flush=True)
time.sleep(float(os.environ.get("FAKE_NF_SECONDS", "0")))
if os.environ.get("FAKE_NF_FAIL_UNIT") in units:
    print("ERROR ~ Kilosort4 ran out of GPU memory", flush=True)
    sys.exit(1)
for u in units:
    b = Path(opt("--results_path")) / "export" / "bundles" / f"{u}.exported"
    (b / "data").mkdir(parents=True)
    (b / "bundle.json").write_text(json.dumps({"unit_id": u, "stage": "exported",
        "files": {"units.nwb": {"bytes": 1000}}}))
    (b / "data" / "units.nwb").write_bytes(b"n" * 1000)
Path(opt("-with-trace")).write_text("task_id\tname\n")
if os.environ.get("FAKE_NF_SCIENCE_RC"):
    task = Path(opt("-work-dir")) / "01/2345"
    task.mkdir(parents=True)
    (task / "error.txt").write_text("missing recording")
sys.exit(int(os.environ.get("FAKE_NF_SCIENCE_RC", "0")))
'''


def recording(path: Path, wells):
    path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(path, "w") as f:
        for w in wells:
            f.create_group(f"wells/{w}")
    (path.parent / "mxassay.metadata").write_text("[runtime]\nfinished=2026-11-05\n")


class LaneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.nas = self.root / "nas"
        self.date = self.nas / "raw" / "P" / "P" / "260901"
        recording(self.date / "M07037" / "Network" / "000011" / "data.raw.h5", ["well000", "well001"])
        recording(self.date / "M07038" / "Network" / "000012" / "data.raw.h5", ["well000"])
        self.rels = ["M07037/Network/000011/data.raw.h5", "M07038/Network/000012/data.raw.h5"]
        self.scratch = self.root / "scratch" / "mea-bench"
        self.scratch.mkdir(parents=True)
        self.shared = self.root / "shared" / "mea-bench"
        bin_ = self.root / "bin"
        bin_.mkdir()
        (bin_ / "hostname").write_text("#!/bin/sh\necho node-a\n")
        (bin_ / "nextflow").write_text(FAKE_NEXTFLOW.replace("/usr/bin/env python3", sys.executable))
        (bin_ / "nvidia-smi").write_text('#!/bin/sh\necho "${FAKE_GPU_FREE:-20000}"\n')
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.nf_root = self.root / "cluster" / "nextflow"
        (self.nf_root / "repo" / "pipeline").mkdir(parents=True)
        (self.nf_root / "repo" / "scripts").mkdir()
        (self.nf_root / "repo" / "scripts" / "params_no_motion.json").write_text(json.dumps(
            {"spikesorting": {"kilosort4": {"sorter": {"batch_size": 60000, "nblocks": 5}}}}))
        (self.nf_root / "mea_env.sh").write_text(
            f'export MEA_REPO={self.nf_root / "repo"}\nexport PATH={bin_}:$PATH\n')
        self.calls = self.root / "calls.jsonl"
        self.env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SLURM_JOB_ID": "7",
                    "SLURM_CPUS_PER_TASK": "16", "FAKE_NF_CALLS": str(self.calls)}
        for k in ("FAKE_NF_SECONDS", "FAKE_NF_CONVERSION_RC", "FAKE_NF_SCIENCE_RC", "FAKE_GPU_FREE",
                  "FAKE_NF_FAIL_UNIT"):
            self.env.pop(k, None)
        self.before = sorted((str(p), p.stat().st_mtime_ns) for p in self.nas.rglob("*"))

    def job(self, token="P-260901-abc", wells=None, heartbeat_s=600, stage_args=("--n_jobs", "8"),
            batch=25000):
        out = self.shared / token
        out.mkdir(parents=True)
        spec = nextflow_lane.spec(project="P", date="260901",
                                  recordings=[{"rel": r, "wells": wells} for r in self.rels],
                                  cpus=16, mem_gb=32, ks4_image="/images/ks4.sif",
                                  stage_args=list(stage_args), ks4_batch_size=batch)
        nextflow_lane.write_lane_files(out, job_spec=spec, scratch_root=str(self.scratch), token=token,
                                       nextflow_root=str(self.nf_root), need_mib=12288, wait_s=5)
        script = nextflow_lane.job_script(
            token=token, project="P", date="260901",
            nodes=[{"node": "node-a", "python": sys.executable, "nas": str(self.nas)}],
            nas_rel="raw/P/P/260901", recordings=self.rels, scratch_root=str(self.scratch),
            results_root=str(self.shared), nextflow_root=str(self.nf_root),
            hdf5_plugin_path="/usr/local/hdf5/lib/plugin", heartbeat_s=heartbeat_s)
        (out.parent / f"{token}.sbatch").write_text(script)
        return out, script

    def run_job(self, script, **env):
        return subprocess.run(["bash", "-c", script], env={**self.env, **env}, capture_output=True,
                              text=True, timeout=120)

    def calls_made(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_old_scratch_is_never_reused_or_marked_for_cleanup(self):
        out, script = self.job()
        old = self.scratch / out.name
        old.mkdir()
        (old / "previous").write_text("keep")
        r = self.run_job(script)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("MEA-BENCH node=", r.stdout)
        self.assertEqual((old / "previous").read_text(), "keep")
        self.assertEqual(self.calls_made(), [])

    def test_check_export_before_skipping_a_well(self):
        f = self.root / "x.exported"
        (f / "data").mkdir(parents=True)
        m = f / "bundle.json"
        m.write_text("{")
        self.assertFalse(nextflow_lane.complete_bundle(f, "x"))
        manifest = {"stage": "exported", "unit_id": "x", "files": {"item": {"bytes": 4}}}
        m.write_text(json.dumps(manifest))
        self.assertFalse(nextflow_lane.complete_bundle(f, "x"))
        file = f / "data/item"
        file.write_text("abc")
        self.assertFalse(nextflow_lane.complete_bundle(f, "x"))
        file.write_text("abcd")
        self.assertTrue(nextflow_lane.complete_bundle(f, "x"))
        self.assertFalse(nextflow_lane.complete_bundle(f, "y"))
        (f / "other").write_text("abcd")
        m.write_text(json.dumps(dict(manifest, files={"../other": {"bytes": 4}})))
        self.assertFalse(nextflow_lane.complete_bundle(f, "x"))

    def test_a_date_is_converted_analysed_and_its_bundles_come_back(self):
        out, script = self.job()
        r = self.run_job(script)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((out / "exit_code").read_text().strip(), "0")
        units = ["P_260901_M07037_000011_well000", "P_260901_M07037_000011_well001",
                 "P_260901_M07038_000012_well000"]
        res = out / "results" / "P" / "260901"
        self.assertEqual(sorted(p.name for p in (res / "bundles").iterdir()), [u + ".exported" for u in units])
        self.assertTrue((res / "nextflow" / "P-260901-abc" / "trace.txt").is_file())
        self.assertIn("MEA-BENCH units: 3", r.stdout)
        self.assertIn("results copied and checked", r.stdout)
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")
        self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in self.nas.rglob("*")), self.before,
                         "recordings untouched")
        conversion, science = self.calls_made()
        self.assertIn(str(self.nf_root / "repo" / "pipeline" / "main_conversion.nf"), conversion)
        self.assertEqual(conversion[conversion.index("-C") + 1].rsplit("/", 1)[-1], "conversion.config")
        self.assertEqual(science[science.index("--stage") + 1], "all")
        self.assertEqual(science[science.index("--n_jobs") + 1], "8")
        self.assertEqual(science[science.index("-C") + 1].rsplit("/", 1)[-1], "bench.config")
        self.assertTrue(science[science.index("--params_file") + 1].endswith("/conversion/params.json"))
        self.assertIn("Kilosort4 settings: scripts/params_no_motion.json batch_size 25000", r.stdout)

    def test_kilosort4_gets_the_batch_size_and_keeps_the_rest(self):
        out, script = self.job()
        r = self.run_job(script.replace('cat "$W/lane.log"', 'cp "$W/conversion/params.json" "$OUT/seen.json"; cat "$W/lane.log"'))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads((out / "seen.json").read_text()),
                         {"spikesorting": {"kilosort4": {"sorter": {"batch_size": 25000, "nblocks": 5}}}})

    def test_without_its_kilosort4_settings_it_stops_and_says_so(self):
        (self.nf_root / "repo" / "scripts" / "params_no_motion.json").unlink()
        out, script = self.job()
        r = self.run_job(script)
        self.assertEqual((out / "exit_code").read_text().strip(), str(nextflow_lane.EXIT_SETUP), r.stdout)
        self.assertIn("params_no_motion.json", r.stdout)
        self.assertEqual(self.calls_made(), [])

    def test_the_converter_gets_every_well_and_the_chosen_ones(self):
        out, script = self.job(wells=["well001"])
        conv_dir = self.scratch.resolve() / "P-260901-abc" / "conversion" / "config"
        # Keep scratch to read the converter's inputs: stop before the copy back.
        r = self.run_job(script.replace('cat "$W/lane.log"', 'cp -r "$W/conversion/config" "$OUT/seen"; cat "$W/lane.log"'))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        recs = json.loads((out / "seen" / "recordings.json").read_text())
        self.assertEqual([(x["wells"], x["well_filter"]) for x in recs], [(["well000", "well001"], ["well001"])],
                         "the second recording has no well001, so it is left out")
        self.assertTrue(recs[0]["input_uri"].startswith("file://" + str(self.scratch.resolve())))
        binds = json.loads((out / "seen" / "unit-bindings.json").read_text())
        self.assertEqual([(b["unit_name"], b["metadata"]["unit_id"]) for b in binds],
                         [("well001", "P_260901_M07037_000011_well001")])
        self.assertFalse(conv_dir.exists())

    def test_quiet_steps_still_print_something(self):
        out, script = self.job(heartbeat_s=1)
        r = self.run_job(script, FAKE_NF_SECONDS="3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MEA-BENCH still running", r.stdout)
        self.assertIn("Submitted process > MEA_PREPROCESSING:job_dispatch", r.stdout)

    def test_a_failed_analysis_says_so_and_brings_back_what_finished(self):
        out, script = self.job()
        r = self.run_job(script, FAKE_NF_SCIENCE_RC="1")
        self.assertEqual((out / "exit_code").read_text().strip(), "1", r.stdout)
        self.assertIn("MEA-BENCH science exit=1", r.stdout)
        errors = out / "results/P/260901/nextflow/P-260901-abc/stage-errors.log"
        self.assertIn("missing recording", errors.read_text())
        self.assertTrue((out / "results" / "P" / "260901" / "nextflow" / "P-260901-abc" / "run-science.out").is_file())

    def test_a_failed_conversion_skips_the_stages(self):
        out, script = self.job()
        r = self.run_job(script, FAKE_NF_CONVERSION_RC="1")
        self.assertEqual((out / "exit_code").read_text().strip(), "1", r.stdout)
        self.assertEqual(len(self.calls_made()), 1)

    def test_no_well_to_analyse(self):
        out, script = self.job(wells=["well005"])
        r = self.run_job(script)
        self.assertEqual((out / "exit_code").read_text().strip(), str(nextflow_lane.EXIT_NO_WELLS), r.stdout)
        self.assertEqual(self.calls_made(), [])

    def test_no_nextflow_setup(self):
        (self.nf_root / "mea_env.sh").unlink()
        out, script = self.job()
        r = self.run_job(script)
        self.assertEqual((out / "exit_code").read_text().strip(), str(nextflow_lane.EXIT_NO_NEXTFLOW), r.stdout)

    def test_a_stop_ends_nextflow_and_its_tasks(self):
        out, script = self.job()
        p = subprocess.Popen(["bash", "-c", script], env={**self.env, "FAKE_NF_SECONDS": "60"},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        end = time.time() + 30
        while time.time() < end and len(self.calls_made()) < 2:
            time.sleep(0.2)
        time.sleep(0.5)
        os.kill(p.pid, signal.SIGTERM)
        p.communicate(timeout=30)
        self.assertEqual((out / "exit_code").read_text().strip(), "143")
        left = subprocess.run(["pgrep", "-f", str(self.root / "bin" / "nextflow")], capture_output=True, text=True)
        self.assertEqual(left.stdout.strip(), "", "nextflow ended with the job")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_the_gpu_wait(self):
        w = self.root / "w"
        w.mkdir()
        gpu = w / "gpu_wait.sh"
        gpu.write_text(nextflow_lane.GPU_WAIT)
        log = w / "lane.log"
        r = subprocess.run(["bash", str(gpu), "12288", "0", str(log)], env={**self.env, "FAKE_GPU_FREE": "20000"})
        self.assertEqual(r.returncode, 0)
        self.assertIn("20000 MiB free, Kilosort4 starts", log.read_text())
        r = subprocess.run(["bash", str(gpu), "12288", "0", str(log)], env={**self.env, "FAKE_GPU_FREE": "8000"})
        self.assertEqual(r.returncode, 75)
        self.assertIn("only 8000 MiB free", log.read_text())
        self.assertTrue((w / ".gpu-busy").exists())

    def test_the_gpu_wait_reaches_kilosort4(self):
        cfg = nextflow_lane.bench_config(nextflow_root="/mnt/mea-cluster/nextflow", gpu_wait="/s/x y/gpu_wait.sh",
                                         need_mib=12288, wait_s=7200, log="/s/x y/lane.log")
        self.assertIn('includeConfig "/mnt/mea-cluster/nextflow/mea_bench.config"', cfg)
        self.assertIn("withName: spikesort_kilosort4", cfg)
        self.assertIn("bash '/s/x y/gpu_wait.sh' 12288 7200 '/s/x y/lane.log'", json.loads(
            cfg.split("beforeScript = ", 1)[1].splitlines()[0]))

    def test_awkward_names_and_unsafe_folders(self):
        s = nextflow_lane.job_script(
            token="P_x-260901-abc", project="Proj 'q' $HOME", date="260901",
            nodes=[{"node": "node-a", "python": "/py", "nas": "/nas"}], nas_rel="raw/Proj 'q' $HOME/260901",
            recordings=["M1/Network/000001/data.raw.h5"], scratch_root=str(self.scratch),
            results_root=str(self.shared), nextflow_root=str(self.nf_root), hdf5_plugin_path="/x/y/z")
        r = subprocess.run(["bash", "-n"], input=s, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        for bad in ("/", "/tmp", "relative/x/y"):
            with self.assertRaises(ValueError):
                nextflow_lane.job_script(token="t", project="p", date="d", nodes=[], nas_rel="x",
                                         recordings=[], scratch_root=bad, results_root=str(self.shared),
                                         nextflow_root=str(self.nf_root), hdf5_plugin_path="/x")
        self.assertEqual(nextflow_lane.unit_name("_P x", "260901", "M1", "000001", "well000"),
                         "u_P_x_260901_M1_000001_well000")

    def test_task_resources_fit_the_job(self):
        r = nextflow_lane.resources(16, 32)
        self.assertEqual(r["postprocessing"]["memory"], "28 GB")
        self.assertEqual((r["bundle_stage"]["cpus"], r["bundle_stage"]["memory"]), (8, "15 GB"))
        self.assertEqual(r["curation"]["cpus"], 2)


if __name__ == "__main__":
    unittest.main()
