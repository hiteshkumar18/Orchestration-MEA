"""The Nextflow lane through the Bench: queued by hand, on the (fake) cluster.

fake_mea_slurm.py runs each job here; a fake `nextflow` (test_nextflow_lane)
plays the converter and the stages. The Bench side is real: the lane choice,
the job's shared folder, following the job, copying its results into the
Nextflow results folder, and carrying a cut run on in its own lane.
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import h5py

import _path  # noqa: F401
from test_nextflow_lane import FAKE_NEXTFLOW
from test_slurm import Base
from watcher import JOB_ACTIVITY, JOB_NETWORK, JOB_NEXTFLOW, LANES


class NextflowBench(Base):
    def setUp(self):
        super().setUp()
        bin_ = self.root / "nf-bin"
        bin_.mkdir()
        (bin_ / "nextflow").write_text(FAKE_NEXTFLOW.replace("/usr/bin/env python3", sys.executable))
        (bin_ / "nextflow").chmod(0o755)
        self.nf_root = self.root / "mea-cluster" / "nextflow"
        (self.nf_root / "repo" / "pipeline").mkdir(parents=True)
        (self.nf_root / "mea_env.sh").write_text(
            f'export MEA_REPO={self.nf_root / "repo"}\nexport PATH={bin_}:$PATH\n')
        self.calls = self.root / "nf-calls.jsonl"
        self.addCleanup(lambda: __import__("os").environ.pop("FAKE_NF_CALLS", None))
        __import__("os").environ["FAKE_NF_CALLS"] = str(self.calls)
        self.nf_out = self.root / "results-nextflow"

    def nodes(self):
        return [{**n, "python": sys.executable} for n in super().nodes()]

    def cfg(self, **kw):
        kw = {"nextflow_enabled": True, "nextflow_root": str(self.nf_root),
              "nextflow_output_dir": str(self.nf_out), "run_activity": False, **kw}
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

    def st(self, w, d, job=JOB_NEXTFLOW):
        return w.state.get(w.state_key(d.resolve(), job))

    def test_a_date_picked_for_nextflow_runs_there_and_its_results_come_back(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        res = w.queue_folders([str(d)], lane="nextflow")
        self.assertEqual([q["job"] for q in res["queued"]], [JOB_NEXTFLOW])
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") in ("done", "failed"), 90),
                        self.st(w, d))
        e = self.st(w, d)
        self.assertEqual(e.get("status"), "done", e)
        res = self.nf_out / "B6J" / "260901"
        self.assertEqual(sorted(p.name for p in (res / "bundles").iterdir()),
                         ["B6J_260901_M07037_000001_well000.exported",
                          "B6J_260901_M07037_000001_well001.exported"])
        self.assertFalse((self.out / "B6J" / "260901").exists(), "nothing in the Bench's own results")
        self.assertEqual(Path(e["output_dir"]), res)
        log = Path(e["log"])
        self.assertTrue(log.is_relative_to(self.nf_out / "B6J"), log)
        text = log.read_text()
        self.assertIn("lane=nextflow", text)
        self.assertIn("results copied and checked", text)
        self.assertEqual(list(self.shared.iterdir()), [], "shared job folder deleted")
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")
        sent = json.loads((self.fake_dir / "state" / f"{e['slurm_job_id']}.json").read_text())
        self.assertEqual((sent["gpu"], sent["cpus"], sent["mem"], sent["minutes"], sent["name"]),
                         (True, 16, 32 * 1024, 24 * 60, "mea-nf-260901"))

    def test_both_lanes_for_one_date(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        res = w.queue_folders([str(d)], lane="both")
        self.assertEqual(sorted(q["job"] for q in res["queued"]), [JOB_NETWORK, JOB_NEXTFLOW])
        self.assertTrue(self.wait_for(lambda: all(self.st(w, d, j).get("status") == "done"
                                                  for j in (JOB_NETWORK, JOB_NEXTFLOW)), 90),
                        (self.st(w, d, JOB_NETWORK), self.st(w, d)))
        self.assertTrue((self.out / "B6J" / "260901" / "M07037" / "well000" / "spike_times.npy").exists())
        self.assertTrue((self.nf_out / "B6J" / "260901" / "bundles").is_dir())

    def test_the_standard_lane_is_unchanged(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        with mock.patch.object(w, "dispatch"):
            self.assertEqual([q["job"] for q in w.queue_folders([str(d)])["queued"]], [JOB_NETWORK])
        self.assertEqual(LANES["standard"], (JOB_NETWORK, JOB_ACTIVITY))
        with self.assertRaises(ValueError):
            w.queue_folders([str(d)], lane="sideways")

    def test_switched_off_it_says_why_and_sends_nothing(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make(nextflow_enabled=False)
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "failed", 30))
        self.assertIn("switched off", self.st(w, d).get("error"))
        self.assertEqual(self.submitted(), 0)

    def test_its_problems_are_named(self):
        c = self.cfg()
        self.assertEqual(c.nextflow_problems(), [])
        self.assertTrue(any("cluster" in p for p in self.cfg(executor="local").nextflow_problems()))
        self.assertTrue(any("mea_env.sh" in p for p in self.cfg(nextflow_root="/nowhere").nextflow_problems()))
        inside = self.cfg(nextflow_output_dir=str(self.out / "nf"))
        self.assertTrue(any("inside" in p for p in inside.nextflow_problems()))
        self.assertTrue(any("24 hours" in p for p in self.cfg(nextflow_hours=48).nextflow_problems()))

    def test_a_run_cut_by_a_restart_comes_back_in_its_own_lane(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        key = w.state_key(d.resolve(), JOB_NEXTFLOW)
        w.state.update(key, status="interrupted", job=JOB_NEXTFLOW, run="260901",
                       started_by="Ana", started_by_email="ana@lab.org", dispatched_at="2026-12-11T00:00:00")
        w._cut_by_restart = [key]
        with mock.patch.object(w, "dispatch") as sent:
            answers = w.resume_interrupted()
        self.assertEqual([q["job"] for a in answers for q in a["queued"]], [JOB_NEXTFLOW])
        self.assertEqual(sent.call_args.args[1], JOB_NEXTFLOW)

    def test_the_standard_report_leaves_nextflow_runs_out(self):
        import api
        with mock.patch.object(api, "_report_folders") as report:
            api._batch_handoff({"id": "b1", "keys": {"/x/P/260901::nextflow"}})
            report.assert_not_called()
            api._batch_handoff({"id": "b2", "keys": {"/x/P/260901::nextflow", "/x/P/260902::network"}})
            report.assert_called_once_with(["/x/P/260902"], "Batch b2")


if __name__ == "__main__":
    unittest.main()
