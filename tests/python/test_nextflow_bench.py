"""The Nextflow lane through the Bench: queued by hand, on the (fake) cluster.

fake_mea_slurm.py runs each job here; a fake `nextflow` (test_nextflow_lane)
plays the converter and the stages. The Bench side is real: the lane choice,
the job's shared folder, following the job, copying its results into the
Nextflow results folder, and carrying a cut run on in its own lane.
"""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import h5py

import _path  # noqa: F401
from test_nextflow_lane import FAKE_NEXTFLOW
from test_slurm import Base
from watcher import JOB_ACTIVITY, JOB_NETWORK, JOB_NEXTFLOW, LANES, JobConfig


class NextflowBench(Base):
    def setUp(self):
        super().setUp()
        towers = mock.patch("nextflow_lane.TOWERS", ("node-a", "node-b", "node-c"))
        towers.start()
        self.addCleanup(towers.stop)
        bin_ = self.root / "nf-bin"
        bin_.mkdir()
        (bin_ / "nextflow").write_text(FAKE_NEXTFLOW.replace("/usr/bin/env python3", sys.executable))
        (bin_ / "nextflow").chmod(0o755)
        self.nf_root = self.root / "mea-cluster" / "nextflow"
        (self.nf_root / "repo" / "pipeline").mkdir(parents=True)
        (self.nf_root / "repo" / "scripts").mkdir()
        (self.nf_root / "repo" / "scripts" / "params_no_motion.json").write_text(json.dumps(
            {"spikesorting": {"kilosort4": {"sorter": {"batch_size": 60000}}}}))
        (self.nf_root / "mea_env.sh").write_text(
            f'export MEA_REPO={self.nf_root / "repo"}\nexport PATH={bin_}:$PATH\n')
        self.calls = self.root / "nf-calls.jsonl"
        for k in ("FAKE_NF_CALLS", "FAKE_NF_SECONDS", "FAKE_NF_FAIL_UNIT"):
            self.addCleanup(os.environ.pop, k, None)
        os.environ["FAKE_NF_CALLS"] = str(self.calls)
        self.nf_out = self.root / "results-nextflow"

    def nodes(self):
        return [{**n, "python": sys.executable} for n in super().nodes()]

    def cfg(self, **kw):
        kw = {"nextflow_enabled": True, "nextflow_root": str(self.nf_root),
              "nextflow_output_dir": str(self.nf_out), "nextflow_nodes": ["node-a", "node-b"], "run_activity": False, **kw}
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

    W0, W1 = "B6J_260901_M07037_000001_well000", "B6J_260901_M07037_000001_well001"

    def jobs_sent(self):
        return sorted((json.loads(f.read_text()) for f in (self.fake_dir / "state").glob("*.json")),
                      key=lambda j: int(j["job_id"]))

    def test_a_date_picked_for_nextflow_runs_one_job_per_well_and_its_results_come_back(self):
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
                         [self.W0 + ".exported", self.W1 + ".exported"])
        self.assertFalse((self.out / "B6J" / "260901").exists(), "nothing in the Bench's own results")
        self.assertEqual(Path(e["output_dir"]), res)
        self.assertEqual({n: u["status"] for n, u in e["nf_units"].items()}, {self.W0: "done", self.W1: "done"})
        log = Path(e["log"])
        self.assertTrue(log.is_relative_to(self.nf_out / "B6J"), log)
        self.assertIn("2 of 2 well(s) done", log.read_text())
        for unit in (self.W0, self.W1):
            text = log.with_name(f"{log.stem}.{unit}.log").read_text()
            self.assertIn("lane=nextflow", text)
            self.assertIn("batch_size 25000", text)
            self.assertIn(f"MEA-BENCH units: 1 {unit}", text)
            self.assertIn("results copied and checked", text)
        self.assertEqual(list(self.shared.iterdir()), [], "shared job folders deleted")
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")
        jobs = self.jobs_sent()
        self.assertEqual([(j["gpu"], j["cpus"], j["mem"], j["minutes"]) for j in jobs],
                         [(True, 16, 32 * 1024, 24 * 60)] * 2)
        self.assertEqual(sorted(j["name"] for j in jobs), ["mea-nf-" + self.W0, "mea-nf-" + self.W1])

    def run_with_list(self, text, **kw):
        """One date of two wells with this list of wells to sort (None: no such file)."""
        d = self.project("B6J", ["260901"]) / "260901"
        listed = self.root / "wells.txt"
        if text is not None:
            listed.write_text(text, encoding="utf-8")
        w = self.make(nextflow_only_units=str(listed), **kw)
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") in ("done", "failed"), 90),
                        self.st(w, d))
        return w, d, self.st(w, d)

    def test_only_the_wells_in_the_list_are_sorted(self):
        typo = "B6J_260901_M07037_000001_well009"
        w, d, e = self.run_with_list(f"\ufeff# picked\r\n\r\n  {self.W1} \r\n{typo} # typo\r\nOther_260901_M1_000001_well000\r\n")
        self.assertEqual(e["status"], "done", e)
        self.assertEqual({n: u["status"] for n, u in e["nf_units"].items()}, {self.W1: "done"})
        self.assertEqual([j["name"] for j in self.jobs_sent()], ["mea-nf-" + self.W1])
        log = Path(e["log"]).read_text()
        self.assertIn("1 of this date's 2 well(s) are in the list", log)
        self.assertIn(f"Listed but not in its recordings: {typo}.", log)
        self.assertNotIn("Other_260901", log)

    def test_the_list_is_read_again_for_each_run(self):
        w, d, e = self.run_with_list(self.W1)
        (self.root / "wells.txt").write_text(f"{self.W0}\n{self.W1}\n")
        w.queue_folders([str(d)], lane="nextflow", rerun=True)
        self.assertTrue(self.wait_for(lambda: len(self.st(w, d).get("nf_units") or {}) == 2
                                      and self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual([j["name"] for j in self.jobs_sent()], ["mea-nf-" + self.W1, "mea-nf-" + self.W0])

    def test_the_setting_is_not_lost_without_a_word(self):
        listed, f = self.root / "wells.txt", self.root / "job.json"
        listed.write_text(self.W1)
        self.cfg(nextflow_only_units=str(listed)).save(f)
        with self.assertLogs("mea.watcher", level="INFO") as logs:
            self.assertEqual(JobConfig.load(f).nextflow_only_units, str(listed))
        self.assertIn("only the 1 well(s) listed in", " ".join(logs.output))
        f.write_text(json.dumps({"nextflow_only_unit": str(listed)}))
        with self.assertLogs("mea.watcher", level="WARNING") as logs:
            self.assertEqual(JobConfig.load(f).nextflow_only_units, "")
        self.assertIn("does not know: nextflow_only_unit.", " ".join(logs.output))

    def test_a_list_that_cannot_be_used_is_refused_before_queueing(self):
        for path in (str(self.root / "nowhere.txt"), ["not", "a", "path"]):
            self.assertIn("could not read the list", " ".join(self.cfg(nextflow_only_units=path).nextflow_problems()))

    def refused(self, text, says):
        _, _, e = self.run_with_list(text)
        self.assertEqual(e["status"], "failed", e)
        self.assertIn(says, e["error"])
        self.assertRegex(e["error"], "^Nothing (was sent|can be sorted): ")
        self.assertEqual(self.jobs_sent(), [])

    def test_a_missing_list_sorts_nothing(self):
        self.refused(None, "could not read the list of wells to sort")

    def test_an_empty_list_sorts_nothing(self):
        self.refused("# none yet\n\n", "is empty")

    def test_a_date_with_no_well_in_the_list_sorts_nothing(self):
        self.refused("Other_260901_M1_000001_well000\n", "0 of this date's 2 well(s)")

    def test_its_wells_go_to_the_computers_listed_one_on_each(self):
        d = self.project("B6J", ["260901"]) / "260901"
        os.environ["FAKE_SLURM_NODES"] = "node-a,node-b,node-c"
        three = self.nodes() + [{**self.nodes()[1], "node": "node-c"}]
        w = self.make(slurm_nodes=three, nextflow_nodes=["node-b", "node-c"], nextflow_max_jobs=3)
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual(sorted(j["want_node"] for j in self.jobs_sent()), ["node-b", "node-c"])
        self.assertIn("to node-b", Path(self.st(w, d)["log"]).read_text())

    def test_one_computer_listed_takes_one_well_at_a_time(self):
        d = self.project("B6J", ["260901"]) / "260901"
        os.environ["FAKE_SLURM_NODES"] = "node-a,node-b"
        os.environ["FAKE_NF_SECONDS"] = "2"
        w = self.make(nextflow_nodes=["node-b"], nextflow_max_jobs=2)
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: len(self.jobs_sent()) >= 1, 30))
        time.sleep(1.5)
        self.assertEqual(len(self.jobs_sent()), 1, "the second well waits for the first")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual([j["want_node"] for j in self.jobs_sent()], ["node-b", "node-b"])

    def test_wells_already_analysed_are_kept(self):
        d = self.project("B6J", ["260901"]) / "260901"
        kept = self.nf_out / "B6J" / "260901" / "bundles" / f"{self.W0}.exported"
        kept.mkdir(parents=True)
        (kept / "data").mkdir()
        (kept / "data" / "result").write_text("from before")
        (kept / "bundle.json").write_text(json.dumps({
            "unit_id": self.W0, "stage": "exported", "files": {"result": {"bytes": 11}}}))
        w = self.make()
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual([j["name"] for j in self.jobs_sent()], ["mea-nf-" + self.W1])
        self.assertEqual((kept / "data" / "result").read_text(), "from before")

    def test_a_failed_well_is_named_and_the_others_come_back(self):
        d = self.project("B6J", ["260901"]) / "260901"
        os.environ["FAKE_NF_FAIL_UNIT"] = self.W1
        w = self.make()
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") in ("done", "failed"), 90))
        e = self.st(w, d)
        self.assertEqual(e["status"], "failed")
        self.assertIn(f"1 of 2 well(s) failed: {self.W1}: Nextflow stopped with exit code 1", e["error"])
        self.assertTrue((self.nf_out / "B6J" / "260901" / "bundles" / f"{self.W0}.exported").is_dir())
        reports = list((self.nf_out / "B6J" / "260901" / "nextflow").iterdir())
        self.assertEqual(len(reports), 2, "both wells' Nextflow reports come back")
        # Queued again, only the failed well is sent.
        os.environ.pop("FAKE_NF_FAIL_UNIT")
        w.queue_folders([str(d)], lane="nextflow", rerun=True)
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "done", 90), self.st(w, d))
        self.assertEqual([j["name"] for j in self.jobs_sent()][2:], ["mea-nf-" + self.W1])

    def test_wells_in_flight_are_followed_again_after_a_restart(self):
        d = self.project("B6J", ["260901"]) / "260901"
        os.environ["FAKE_NF_SECONDS"] = "4"
        w = self.make()
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "running", 30), self.st(w, d))
        w._halt.set()                              # the server stops; the jobs carry on
        time.sleep(1.5)
        w2 = self.make(reconcile=True)
        self.assertTrue(self.wait_for(lambda: self.st(w2, d).get("status") == "done", 90), self.st(w2, d))
        self.assertEqual(len(self.jobs_sent()), 2, "followed, not sent again")

    def test_a_hold_cancels_the_wells_in_flight(self):
        d = self.project("B6J", ["260901"]) / "260901"
        os.environ["FAKE_NF_SECONDS"] = "60"
        w = self.make(nextflow_max_jobs=1)
        w.queue_folders([str(d)], lane="nextflow")
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "running", 30), self.st(w, d))
        w.hold([w.state_key(d.resolve(), JOB_NEXTFLOW)])
        self.assertTrue(self.wait_for(lambda: self.st(w, d).get("status") == "held", 60), self.st(w, d))
        self.assertEqual(len(self.jobs_sent()), 1, "the second well was never sent")
        self.assertEqual(self.jobs_sent()[0]["state"], "CANCELLED")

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
        self.assertFalse((self.fake_dir / "state").exists())
        self.assertEqual(self.submitted(), 0)

    def test_each_pipeline_checks_its_own_jobs(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        for lane, expected in (("standard", [JOB_NETWORK]), ("nextflow", [JOB_NEXTFLOW]),
                               ("both", [JOB_NETWORK, JOB_NEXTFLOW])):
            row, = w.inspect_folders([str(d)], lane=lane)
            self.assertEqual([j["job"] for j in row["jobs"]], expected)
        self.assertEqual(self.jobs_sent(), [])

    def test_only_explicit_configured_towers_and_separate_output(self):
        for nodes in ([], ["BenShalomLabServer"], ["node-c"], ["node-a", "unknown"]):
            with self.subTest(nodes=nodes):
                self.assertIn("labtower", " ".join(self.cfg(nextflow_nodes=nodes).nextflow_problems()))
        self.assertIn("NAS", " ".join(self.cfg(nextflow_output_dir=str(self.lab / "results")).nextflow_problems()))

    def test_exit_zero_without_a_complete_export_is_a_failure(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        out = self.shared / "test-missing"
        out.mkdir(parents=True)
        (out / "exit_code").write_text("0")
        u = {"token": out.name}
        w._end_nextflow_well(d, self.W0, u, "COMPLETED", {}, "node-a", out / "log", lambda msg: None)
        self.assertEqual(u["status"], "failed")
        self.assertIn("complete result", u["error"])
        self.assertTrue(out.is_dir())

    def test_failed_stage_explains_why_to_the_person_who_queued_it(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        for token, reason, expected in (("gpu", "CUDA out of memory", "graphics card"),
                                        ("prep", "Preprocessing incomplete for block0", "stage-errors.log")):
            out = self.shared / token
            out.mkdir(parents=True)
            (out / "exit_code").write_text("1")
            log = self.root / f"{token}.log"
            log.write_text(reason)
            u = {"token": token}
            w._end_nextflow_well(d, self.W0, u, "FAILED", {}, "node-b", log, lambda msg: None)
            self.assertEqual(u["status"], "failed")
            self.assertIn(expected, u["error"])

    def test_shared_folder_collision_keeps_previous_data(self):
        import slurm_backend
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        out = self.shared / "old"
        out.mkdir(parents=True)
        (out / "previous").write_text("keep")
        with mock.patch.object(slurm_backend, "token_for", return_value=out.name):
            with self.assertRaises(slurm_backend.SlurmError):
                w._submit_nextflow_well(d, self.W0, {}, "node-a")
        self.assertEqual((out / "previous").read_text(), "keep")
        self.assertEqual(self.jobs_sent(), [])

    def test_nextflow_details_count_only_its_wells_and_show_only_its_outputs(self):
        import api
        w = self.make()
        run = dict(key="date::nextflow", id=7, status="running", job=JOB_NEXTFLOW,
                   folder="/lab/P/260901", output_dir=str(self.nf_out / "P/260901"))
        w.history = mock.Mock()
        w.history.current_run_id.return_value = 7
        with mock.patch.object(api, "get_watcher", return_value=w), mock.patch.object(api, "api_reports") as reports:
            with mock.patch.object(w.state, "get", return_value={"nf_units": {
                    self.W0: {"status": "done"}, self.W1: {"status": "running"}}}):
                detail = api._run_detail(run)
                self.assertEqual(detail["progress"]["fraction"], 0.5)
                self.assertIn(str(self.nf_out / "P/260901/bundles"), str(detail["outputs"]))
                self.assertIsNone(api._run_detail(dict(run, id=6))["progress"])
                reports.assert_not_called()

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
