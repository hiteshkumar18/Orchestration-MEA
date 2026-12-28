"""Axonal tracking through the Bench: dates picked by hand, one cluster job per
well, on every cluster computer.

fake_mea_slurm.py runs each job here and a small script plays the axon
folder's Python (the analysis itself needs a graphics card and mea_modules).
The Bench side is real: the lane, the job script, following the jobs, copying
each well's results, and what the Axonal tracking page is told.
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import h5py

import _path  # noqa: F401
import axon_lane
from test_slurm import Base
from watcher import JOB_AXON

# Plays <axon_root>/venv/bin/python: axon_recon.py's steps, or a real Python for the rest.
FAKE_PYTHON = """#!{python}
import json, os, sys, pathlib
a = [x for x in sys.argv[1:] if x != "-u"]
if not a[0].endswith("axon_recon.py"):
    os.execv({python!r}, [{python!r}, *a])
step, rest = a[1], a[2:a.index("--jobs")]
out = pathlib.Path(rest[-1])
out.mkdir(parents=True, exist_ok=True)
unit = rest[1] if step == "prepare" else json.loads((out / "prepare.json").read_text())["well"]
with open(os.environ["FAKE_AXON_CALLS"], "a") as fh:
    fh.write(json.dumps([step, unit, rest[0], os.environ.get("CUDA_VISIBLE_DEVICES")]) + "\\n")
print("doing", step, unit, flush=True)
if step == "prepare":
    (out / "prepare.json").write_text(json.dumps({{"well": unit}}))
    (out / "joined").mkdir()
    (out / "joined" / "big.raw").write_text("in-between file")
if os.environ.get("FAKE_AXON_FAIL") == step + unit:
    print("ValueError: broken")
    sys.exit(1)
if step == "sort":
    if os.environ.get("FAKE_AXON_SILENT") == unit:
        (out / "skipped.json").write_text(json.dumps({{"reason": "Almost no signal in this well."}}))
        sys.exit(10)
    if os.environ.get("FAKE_AXON_MEMORY") and os.environ.get("CUDA_VISIBLE_DEVICES") is None:
        print("torch.OutOfMemoryError: CUDA out of memory.")
        sys.exit(1)
    (out / "sort").mkdir(exist_ok=True)
    (out / "sort" / "sort.json").write_text("{{}}")
    (out / "sort" / "spikes.npz").write_text("spikes")
if step == "recover":
    ax = out / "axons"
    (ax / "units" / "unit_7").mkdir(parents=True)
    (ax / "units" / "unit_7" / "footprint.png").write_text("picture")
    (ax / "all_axons.png").write_text("picture")
    (ax / "neurons.csv").write_text(
        "unit,status,spikes,branches,total_length_um,velocity_m_s\\n7,axon,900,3,812.4,0.45\\n8,no axon,500,,,\\n")
    (ax / "summary.json").write_text(json.dumps({{"neurons": 2, "with_axon": 1, "median_velocity_m_s": 0.45,
                                                 "median_length_um": 812.4, "errors": 0}}))
"""
SMI = "#!/bin/sh\necho 11000\n"


class AxonBench(Base):
    def setUp(self):
        super().setUp()
        self.axon_root = self.root / "mea-cluster" / "axon"
        (self.axon_root / "modules" / "mea_modules").mkdir(parents=True)
        python = self.axon_root / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(FAKE_PYTHON.format(python=sys.executable))
        python.chmod(0o755)
        smi = self.root / "smi"
        smi.mkdir()
        (smi / "nvidia-smi").write_text(SMI)
        (smi / "nvidia-smi").chmod(0o755)
        self.smi = smi / "nvidia-smi"
        self.calls = self.root / "axon-calls.jsonl"
        self.axon_out = self.root / "results-axons"
        env = mock.patch.dict(os.environ, {"PATH": f"{smi}:{os.environ['PATH']}", "FAKE_AXON_CALLS": str(self.calls),
                                           "FAKE_SLURM_NODES": "node-a,node-b", "FAKE_SLURM_ONE_EACH": "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CUDA_VISIBLE_DEVICES", None)

    def cfg(self, **kw):
        return super().cfg(**{"axon_enabled": True, "axon_root": str(self.axon_root),
                              "axon_output_dir": str(self.axon_out), **kw})

    def project(self, name, dates, wells=("well000", "well001"), assays=("AxonTracking", "Network")):
        p = self.lab / name / name
        for d in dates:
            for i, assay in enumerate(assays):
                r = p / d / "M07037" / assay / f"00000{i + 1}"
                r.mkdir(parents=True)
                with h5py.File(r / "data.raw.h5", "w") as f:
                    for w in wells:
                        f.create_group(f"wells/{w}")
                (r / "mxassay.metadata").write_text("[runtime]\nfinished=2026-11-05\n")
        return p

    def st(self, w, d):
        return w.state.get(w.state_key(d.resolve(), JOB_AXON))

    def ended(self, w, d):
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") in ("done", "failed"), 60), self.st(w, d))
        return self.st(w, d)

    def ran(self):
        return [json.loads(x) for x in self.calls.read_text().splitlines()]

    W0, W1 = "B6J_260901_M07037_000001_well000", "B6J_260901_M07037_000001_well001"

    def test_a_date_runs_one_job_per_well_on_every_computer(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        res = w.queue_folders([str(d)], lane="axon", user={"name": "Ana", "email": "a@lab.org"})
        self.assertEqual([q["job"] for q in res["queued"]], [JOB_AXON])
        e = self.ended(w, d)
        self.assertEqual(e["status"], "done", e)
        folder = self.axon_out / "B6J" / "260901"
        self.assertEqual({p.name for p in folder.iterdir() if p.name.startswith("B6J")}, {self.W0, self.W1},
                         "the AxonTracking recording only")
        for unit in (self.W0, self.W1):
            self.assertTrue(axon_lane.complete_unit(folder / unit, unit))
            self.assertFalse((folder / unit / "joined").exists(), "in-between files stay behind")
            self.assertIn("doing recover", (folder / unit / "run.log").read_text())
            self.assertEqual(axon_lane.well_result(folder / unit),
                             {"neurons": 2, "axons": 1, "velocity_m_s": 0.45, "length_um": 812.4, "errors": 0})
            self.assertEqual(e["nf_units"][unit]["step"], "3 of 3 · Tracking axons")
        rows = axon_lane.neurons(folder / self.W0)
        self.assertEqual([(r["unit"], r["status"], r["branches"], r["length_um"], r["picture"]) for r in rows],
                         [("7", "axon", 3, 812.4, True), ("8", "no axon", 0, None, False)])
        self.assertEqual({u["node"] for u in e["nf_units"].values()}, {"node-a", "node-b"})
        self.assertTrue(any("ben-shalom_nas" in c[2] for c in self.ran()), "node-b reads its own mount")
        self.assertFalse((self.out / "B6J" / "260901").exists(), "nothing in MEA Orchestration's results")
        self.assertEqual(list(self.shared.iterdir()), [], "shared job folders deleted")
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")

    def test_a_silent_well_is_an_answer_not_a_failure(self):
        os.environ["FAKE_AXON_SILENT"] = "well001"
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="axon")
        e = self.ended(w, d)
        self.assertEqual(e["status"], "done", e)
        self.assertEqual(axon_lane.well_result(self.axon_out / "B6J" / "260901" / self.W1),
                         {"skipped": "Almost no signal in this well."})
        self.assertNotIn(["recover", "well001"], [c[:2] for c in self.ran()])

    def test_try_again_runs_only_the_failed_well(self):
        os.environ["FAKE_AXON_FAIL"] = "recoverwell001"
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="axon")
        e = self.ended(w, d)
        self.assertEqual(e["status"], "failed", e)
        self.assertIn("tracking the axons failed", e["nf_units"][self.W1]["error"])
        self.assertEqual(e["nf_units"][self.W0]["status"], "done")
        os.environ.pop("FAKE_AXON_FAIL")
        self.calls.write_text("")
        w.queue_folders([str(d)], lane="axon", rerun=True)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 60), self.st(w, d))
        self.assertEqual([c[:2] for c in self.ran()], [[s, "well001"] for s in ("prepare", "sort", "recover")])
        again = w.queue_folders([str(d)], lane="axon")
        self.assertEqual(again["queued"], [])

    def test_a_full_graphics_card_falls_back_to_the_processor(self):
        d = self.project("B6J", ["260901"], wells=("well000",)) / "260901"
        w = self.make()
        self.smi.write_text("#!/bin/sh\necho 900\n")            # too little free before it starts
        w.queue_folders([str(d)], lane="axon")
        self.assertEqual(self.ended(w, d)["status"], "done")
        self.assertEqual([c[3] for c in self.ran() if c[0] == "sort"], [""])
        self.smi.write_text(SMI)                                # runs out while sorting
        os.environ["FAKE_AXON_MEMORY"] = "1"
        self.calls.write_text("")
        d2 = self.project("B6J", ["260902"], wells=("well000",)) / "260902"
        w.queue_folders([str(d2)], lane="axon")
        self.assertEqual(self.ended(w, d2)["status"], "done")
        self.assertEqual([c[3] for c in self.ran() if c[0] == "sort"], [None, ""])

    def test_a_date_without_axontracking_or_switched_off_never_starts(self):
        d = self.project("B6J", ["260901"], assays=("Network",)) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="axon")
        self.assertNotEqual(self.st(w, d).get("status"), "done")
        self.assertFalse(self.calls.exists())
        d2 = self.project("B6J", ["260902"]) / "260902"
        off = self.make(axon_enabled=False)
        off.queue_folders([str(d2)], lane="axon")
        self.assertIn("switched off", self.ended(off, d2)["error"])
        self.assertFalse(self.calls.exists())

    def test_only_a_date_someone_picks_is_analysed(self):
        self.assertNotIn(JOB_AXON, self.cfg().enabled_jobs())

    def test_its_results_never_share_a_folder(self):
        self.assertEqual(self.cfg().axon_problems(), [])
        for bad in (str(self.out), str(self.out / "axons"), str(self.nas / "axons"), "axons", ""):
            self.assertTrue(self.cfg(axon_output_dir=bad).axon_problems(), bad)
        self.assertIn("software", " ".join(self.cfg(axon_root="/nonexistent/axon").axon_problems()))
        self.assertTrue(self.cfg(executor="local").axon_problems())


class StepTest(unittest.TestCase):
    def test_the_last_step_named_is_the_one_shown(self):
        self.assertIsNone(axon_lane.step_of("MEA-BENCH node=node-a"))
        self.assertEqual(axon_lane.step_of("MEA-BENCH step 1 of 3 · Reading the recording\nx\n"
                                           "MEA-BENCH step 2 of 3 · Finding neurons\n"), "2 of 3 · Finding neurons")


if __name__ == "__main__":
    unittest.main()
