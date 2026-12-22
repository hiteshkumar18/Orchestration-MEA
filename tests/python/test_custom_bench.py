"""Custom pipelines through the Bench: queued by hand with a saved recipe, on
the (fake) cluster.

fake_mea_slurm.py runs each job here; test_custom_lane's fakes play Nextflow
and MEA-Analysis. The Bench side is real: the lane and its recipe, one job per
well, following the jobs, copying each well's results into the recipe's own
folder, and knowing afterwards which recipe a date was analysed with.
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import h5py

import _path  # noqa: F401
import recipes
from test_custom_lane import FAKE_PROBEINTERFACE, FAKE_ROUTINE, FAKE_SI, FAKE_STAGED_NEXTFLOW
from test_slurm import Base
from watcher import JOB_CUSTOM


class CustomBench(Base):
    def setUp(self):
        super().setUp()
        towers = mock.patch("nextflow_lane.TOWERS", ("node-a", "node-b"))
        towers.start()
        self.addCleanup(towers.stop)
        bin_ = self.root / "nf-bin"
        bin_.mkdir()
        (bin_ / "nextflow").write_text(FAKE_STAGED_NEXTFLOW.replace("/usr/bin/env python3", sys.executable))
        (bin_ / "nextflow").chmod(0o755)
        self.nf_root = self.root / "mea-cluster" / "nextflow"
        (self.nf_root / "repo" / "pipeline").mkdir(parents=True)
        (self.nf_root / "repo" / "scripts").mkdir()
        (self.nf_root / "repo" / "scripts" / "params_no_motion.json").write_text(json.dumps(
            {"spikesorting": {"kilosort4": {"sorter": {"batch_size": 60000}}}}))
        (self.nf_root / "mea_env.sh").write_text(
            f'export MEA_REPO={self.nf_root / "repo"}\nexport PATH={bin_}:$PATH\n')
        (self.repo / "mea_analysis_routine.py").write_text(FAKE_ROUTINE)
        (self.repo / "spikeinterface").mkdir()
        (self.repo / "spikeinterface" / "__init__.py").write_text("")
        (self.repo / "spikeinterface" / "full.py").write_text(FAKE_SI)
        (self.repo / "probeinterface.py").write_text(FAKE_PROBEINTERFACE)
        self.calls = self.root / "nf-calls.jsonl"
        self.addCleanup(os.environ.pop, "FAKE_NF_CALLS", None)
        os.environ["FAKE_NF_CALLS"] = str(self.calls)
        self.custom_out = self.root / "results-custom"
        os.environ["FAKE_SLURM_NODES"] = "node-a,node-b"

    def cfg(self, **kw):
        kw = {"custom_enabled": True, "nextflow_root": str(self.nf_root),
              "nextflow_output_dir": str(self.root / "results-nextflow"),
              "custom_output_dir": str(self.custom_out), "nextflow_nodes": ["node-a", "node-b"],
              "run_activity": False, **kw}
        return super().cfg(**kw)

    def project(self, name, dates):
        p = self.lab / name / name
        for d in dates:
            r = p / d / "M07037" / "Network" / "000001"
            r.mkdir(parents=True)
            with h5py.File(r / "data.raw.h5", "w") as f:
                for w in ("well000", "well001"):
                    f.create_group(f"wells/{w}")
            (r / "mxassay.metadata").write_text("[runtime]\nfinished=2026-11-05\n")
        return p

    def recipe(self, name="NF sort, standard bursts", **steps):
        s = {"prepare": "nextflow", "clean": "nextflow", "spikes": "nextflow_ks4", "tidy": "standard",
             "reports": "standard", "export": "skip", **steps}
        r = {"id": "r1", "name": name, "steps": s, "settings": recipes.default_settings(s)}
        r["folder"], r["summary"] = recipes.folder_name(r), recipes.summary(s)
        return r

    def st(self, w, d):
        return w.state.get(w.state_key(d.resolve(), JOB_CUSTOM))

    def jobs_sent(self):
        return sorted((json.loads(f.read_text()) for f in (self.fake_dir / "state").glob("*.json")),
                      key=lambda j: int(j["job_id"]))

    W0, W1 = "B6J_260901_M07037_000001_well000", "B6J_260901_M07037_000001_well001"

    def test_a_date_runs_its_recipe_one_job_per_well_into_the_recipes_folder(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        r = self.recipe()
        res = w.queue_folders([str(d)], lane="custom", recipe=r, user={"name": "Ana", "email": "a@lab.org"})
        self.assertEqual([q["job"] for q in res["queued"]], [JOB_CUSTOM])
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") in ("done", "failed"), 90),
                        self.st(w, d))
        e = self.st(w, d)
        self.assertEqual(e.get("status"), "done", e)
        self.assertEqual(e["recipe"]["name"], "NF sort, standard bursts")
        self.assertIn("Custom pipeline: NF sort", e["job_label"])
        folder = self.custom_out / "B6J" / "260901" / r["folder"]
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [self.W0, self.W1])
        for unit in (self.W0, self.W1):
            self.assertTrue((folder / unit / "done.json").is_file())
            self.assertTrue((folder / unit / "nextflow" / f"{unit}.sorted").is_dir())
        self.assertFalse((self.out / "B6J" / "260901").exists(), "nothing in MEA Orchestration's results")
        self.assertFalse((self.root / "results-nextflow").exists(), "nothing in Nextflow's results")
        log = Path(e["log"])
        self.assertTrue(log.is_relative_to(self.custom_out / "B6J"), log)
        text = log.read_text()
        self.assertIn("Custom pipeline “NF sort, standard bursts”", text)
        self.assertIn("2 of 2 well(s) done", text)
        jobs = self.jobs_sent()
        self.assertEqual(sorted(j["name"] for j in jobs), ["mea-cp-" + self.W0, "mea-cp-" + self.W1])
        self.assertEqual({j["gpu"] for j in jobs}, {True})
        self.assertEqual(list(self.shared.iterdir()), [], "shared job folders deleted")

    def test_the_same_recipe_is_not_run_twice_but_another_one_is(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        r = self.recipe()
        w.queue_folders([str(d)], lane="custom", recipe=r)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        again = w.queue_folders([str(d)], lane="custom", recipe=r)
        self.assertEqual(again["queued"], [])
        self.assertIn("already analysed", again["skipped"][0]["reason"])
        info = w.inspect_folders([str(d)], lane="custom", recipe=r)[0]["jobs"][0]
        self.assertTrue(info["analysed"])
        other = self.recipe(name="Everything standard", prepare="standard", clean="standard",
                            spikes="standard_detect", tidy="skip")
        self.assertFalse(w.inspect_folders([str(d)], lane="custom", recipe=other)[0]["jobs"][0]["analysed"])
        res = w.queue_folders([str(d)], lane="custom", recipe=other)
        self.assertEqual(len(res["queued"]), 1)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done"
                                      and self.st(w, d)["recipe"]["name"] == "Everything standard", 90),
                        self.st(w, d))
        both = sorted(p.name for p in (self.custom_out / "B6J" / "260901").iterdir())
        self.assertEqual(both, sorted([r["folder"], other["folder"]]))
        # No graphics card asked for a recipe without Kilosort.
        self.assertEqual([j["gpu"] for j in self.jobs_sent()[-2:]], [False, False])

    def test_switched_off_or_impossible_recipes_never_start(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make(custom_enabled=False)
        w.queue_folders([str(d)], lane="custom", recipe=self.recipe())
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "failed", 30))
        self.assertIn("switched off", self.st(w, d)["error"])
        w2 = self.make()
        bad = self.recipe(clean="standard")              # Nextflow after a standard step
        w2.queue_folders([str(d)], lane="custom", recipe=bad, rerun=True)
        self.assertTrue(self.wait_for(lambda: "import step" in (self.st(w2, d).get("error") or ""), 30),
                        self.st(w2, d))
        self.assertEqual(self.jobs_sent(), [])
        with self.assertRaises(ValueError):
            w2.queue_folders([str(d)], lane="custom")

    def test_only_recipes_with_nextflow_are_kept_to_the_towers(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make(nextflow_nodes=["node-a"])
        std = self.recipe(name="Standard only", prepare="standard", clean="standard", spikes="standard_detect",
                          tidy="skip")
        w.queue_folders([str(d)], lane="custom", recipe=std)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual(sorted(j["want_node"] for j in self.jobs_sent()), ["node-a", "node-b"])
        mixed = self.recipe(name="With Nextflow")
        w.queue_folders([str(d)], lane="custom", recipe=mixed)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done"
                                      and self.st(w, d)["recipe"]["name"] == "With Nextflow", 90), self.st(w, d))
        self.assertEqual([j["want_node"] for j in self.jobs_sent()[2:]], ["node-a", "node-a"])

    def test_standard_first_needs_the_import_step_switched_on(self):
        d = self.project("B6J", ["260901"]) / "260901"
        first = self.recipe(name="Standard then Nextflow", prepare="standard", clean="standard")
        w = self.make()
        w.queue_folders([str(d)], lane="custom", recipe=first)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "failed", 30), self.st(w, d))
        self.assertIn("import step", self.st(w, d)["error"])
        self.assertEqual(self.jobs_sent(), [])
        w2 = self.make(nextflow_import_ready=True)
        w2.queue_folders([str(d)], lane="custom", recipe=first, rerun=True)
        self.assertTrue(self.wait_for(lambda: self.st(w2, d).get("status") in ("done", "failed"), 90), self.st(w2, d))
        self.assertEqual(self.st(w2, d)["status"], "done", self.st(w2, d))
        stages = [json.loads(line)["stage"] for line in self.calls.read_text().splitlines()
                  if line.startswith("{") and "stage" in json.loads(line)]
        self.assertEqual(sorted(stages), ["import_prepared"] * 2 + ["sorting"] * 2, "both wells")

    def test_a_failed_well_says_where_its_logs_are(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        r = self.recipe()
        os.environ["FAKE_STD_FAIL"] = "1"
        self.addCleanup(os.environ.pop, "FAKE_STD_FAIL", None)
        w.queue_folders([str(d)], lane="custom", recipe=r)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "failed", 90), self.st(w, d))
        e = self.st(w, d)
        self.assertIn("MEA Orchestration's steps stopped", e["error"])
        self.assertIn(f"{r['folder']}/{self.W0}/logs/", e["error"])
        self.assertTrue((self.custom_out / "B6J" / "260901" / r["folder"] / self.W0 / "logs"
                         / "run-standard.out").is_file())
        # The same pipeline again needs "analyse again"; another one is simply a new run.
        self.assertEqual(w.queue_folders([str(d)], lane="custom", recipe=r)["queued"], [])
        other = self.recipe(name="Everything standard", prepare="standard", clean="standard",
                            spikes="standard_detect", tidy="skip")
        self.assertEqual(len(w.queue_folders([str(d)], lane="custom", recipe=other)["queued"]), 1)


if __name__ == "__main__":
    unittest.main()
