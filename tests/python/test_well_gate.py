"""Re-running a date that was stopped part way (261117, 2026-12-04).

Aadhavan's Network run of 261117 was stopped, queued again and finished with
9 of 25 wells "failed"; queued a third time, all 25 "failed" in a minute.
None had gone wrong: 19 wells were already analysed (the pipeline crashed
resuming from their emptied working folder, "local variable 'si_file'
referenced before assignment"), and the 6 wells of recording 000045 were in an
85 KB file with no samples ("[Errno 22] Invalid argument"). The date had also
been queued as .../kohlLab/... and .../KohlLab/..., two keys for one folder.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import h5py
import numpy as np

import _path  # noqa: F401
import well_gate
from rundetail import parse_job_log
from watcher import JOB_ACTIVITY, JOB_NETWORK, JobConfig, Watcher, true_case

ROUTINE = "/mea/mea_analysis_routine.py"


def launch(rec, well):
    return (f"[2026-12-04 14:58:30,000] INFO: [DRIVER] Launching: python3 {ROUTINE} "
            f"'{rec}' --rec rec0000 --well {well} --output-dir '/out' --skip-spikesorting\n")


def started(rec, well):
    """What the pipeline logs once it has started a well."""
    return (launch(rec, well) + f"[2026-12-04 14:58:31,000] INFO: Processing : {rec} "
            f"recording : rec0000 well_id : {well}\n")


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "out"

    def recording(self, run="000034", samples=100, size_pad=0):
        """A MaxTwo-shaped recording with `samples` samples per channel."""
        f = self.root / "nas" / "Proj" / "Proj" / "261117" / "M07297" / "Network" / run / "data.raw.h5"
        f.parent.mkdir(parents=True, exist_ok=True)
        with h5py.File(f, "w") as h:
            for well in ("well000", "well001"):
                h.create_dataset(f"recordings/rec0000/{well}/groups/routed/raw",
                                 data=np.zeros((4, samples), dtype=np.uint16))
        if size_pad:
            with open(f, "ab") as fh:
                fh.truncate(size_pad)
        return str(f)

    def well(self, rec, well="well000", stage=2, results=True, binary="empty"):
        """The well's output folder as an earlier run left it."""
        d = well_gate.well_dir(rec, well, str(self.out))
        (d / "checkpoints").mkdir(parents=True, exist_ok=True)
        (d / "checkpoints" / f"Proj_000034_{well}_checkpoint.json").write_text(json.dumps({
            "stage": stage, "processing_mode": "spike_detection_only",
            "last_updated": "2026-12-04T14:55:00", "output_dir": "/gone/scratch/path"}))
        if results:
            (d / "network_results.json").write_text("{}")
        if binary == "empty":
            (d / "binary").mkdir()
        elif binary == "saved":
            (d / "binary").mkdir()
            (d / "binary" / "si_folder.json").write_text("{}")
        return d

    def args(self, rec, well="well000", *extra):
        return [ROUTINE, rec, "--rec", "rec0000", "--well", well,
                "--output-dir", str(self.out), "--skip-spikesorting", "--clean-up", *extra]


class DecideTest(Case):
    def test_well_dir_follows_the_pipeline_layout(self):
        rec = self.recording()
        self.assertEqual(well_gate.well_dir(rec, "well003", "/out"),
                         Path("/out/Proj/261117/M07297/Network/000034/well003"))

    def test_finished_well_is_kept(self):
        rec = self.recording()
        d = self.well(rec)
        args, say, run = well_gate.decide(self.args(rec))
        self.assertFalse(run)
        self.assertTrue(say.startswith("MEA-BENCH well000: already analysed in an earlier run"))
        self.assertTrue(say.endswith("its results are kept"))
        # With no binary/ left at all, the same; and with clean-up off, when
        # binary/ still holds the recording the pipeline could carry on from.
        (d / "binary").rmdir()
        self.assertFalse(well_gate.decide(self.args(rec))[2])
        self.well(rec, binary="saved")
        self.assertFalse(well_gate.decide(self.args(rec))[2])

    def test_cleaned_up_before_it_finished_starts_again(self):
        rec = self.recording()
        self.well(rec, results=False)
        args, say, run = well_gate.decide(self.args(rec))
        self.assertTrue(run)
        self.assertEqual(args, self.args(rec) + ["--force-restart"])
        self.assertIn("starting again from the beginning", say)

    def test_everything_else_runs_unchanged(self):
        rec = self.recording()
        new = self.args(rec)
        self.assertEqual(well_gate.decide(new), (new, None, True))        # never run
        self.well(rec, results=False, binary="saved")                      # resumable
        self.assertEqual(well_gate.decide(new), (new, None, True))
        self.well(rec, well="well001", stage=1, binary="empty")            # mid-preprocessing
        self.assertEqual(well_gate.decide(self.args(rec, "well001"))[2], True)
        self.assertIsNone(well_gate.decide(self.args(rec, "well001"))[1])
        other = ["/mea/run_pipeline_driver.py", rec]                       # not a well
        self.assertEqual(well_gate.decide(other), (other, None, True))

    def test_sorting_a_well_that_was_only_detected_starts_again(self):
        # Nothing saved to sort from, so the pipeline would crash resuming.
        rec = self.recording()
        self.well(rec)
        sorting = [a for a in self.args(rec) if a != "--skip-spikesorting"]
        self.assertEqual(well_gate.decide(sorting)[0], sorting + ["--force-restart"])
        # A sorted well that finished is left to the pipeline, which skips it.
        self.well(rec, well="well001", stage=10)
        sorting = [a for a in self.args(rec, "well001") if a != "--skip-spikesorting"]
        self.assertEqual(well_gate.decide(sorting), (sorting, None, True))

    def test_asking_for_work_again_bypasses_it(self):
        rec = self.recording()
        self.well(rec)
        for redo in (["--force-restart"], ["--resume-from", "preprocessing"],
                     ["--reanalyze-bursts"], ["--rerun-analyzer"]):
            a = self.args(rec, "well000", *redo)
            self.assertEqual(well_gate.decide(a), (a, None, True), redo)
        with mock.patch.dict(os.environ, {"MEA_WELL_GATE": "0"}):
            self.assertTrue(well_gate.decide(self.args(rec))[2])

    def test_empty_recording(self):
        rec = self.recording(run="000045", samples=0)
        args, say, run = well_gate.decide(self.args(rec, "well001"))
        self.assertFalse(run)
        self.assertRegex(say, r"^MEA-BENCH well001: empty recording — 000045 holds no samples "
                              r"\(\d+ KB file\)")
        # Asking again does not put samples in it.
        self.assertFalse(well_gate.decide(self.args(rec, "well001", "--force-restart"))[2])
        # Big files are never opened; they have samples.
        big = self.recording(run="000046", samples=0, size_pad=well_gate.EMPTY_MAX_BYTES + 1)
        self.assertTrue(well_gate.decide(self.args(big))[2])


class RedoTest(unittest.TestCase):
    """"Analyse again" → "Redo every well": --force-restart for that date only."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.date = root / "P" / "P" / "261117"
        rec = self.date / "M07297" / "Network" / "000034" / "data.raw.h5"
        rec.parent.mkdir(parents=True)
        rec.write_bytes(b"")
        self.w = Watcher(JobConfig(work_dir=str(root / "work"), watch_dir=str(root), dry_run=True,
                                   driver_options={"skip_spikesorting": True, "clean_up": True}),
                         reconcile=False)
        self.key = self.w.state_key(self.date.resolve(), JOB_NETWORK)

    def command(self, **kw):
        self.w.dispatch(self.date, JOB_NETWORK, **kw)
        return self.w.state.get(self.key)["command"]

    def test_redo_restarts_every_well_of_that_date_only(self):
        self.assertNotIn("--force-restart", self.command())
        self.assertIn("--force-restart", self.command(redo=True))
        self.assertTrue(self.w.state.get(self.key)["redo"])
        self.assertFalse(self.w.cfg.driver_options.get("force_restart"),
                         "the saved settings are not changed")
        self.w.dispatch(self.date, JOB_ACTIVITY, redo=True)
        act = self.w.state.get(self.w.state_key(self.date.resolve(), JOB_ACTIVITY))
        self.assertFalse(act["redo"])

    def test_a_redo_cut_short_stays_a_redo(self):
        for cut in ("interrupted", "held"):
            self.w.state.update(self.key, status=cut, redo=True)
            self.assertIn("--force-restart", self.command(), cut)
        # Once it has run, the next queueing is a plain one again.
        self.w.state.update(self.key, status="done", redo=True)
        self.assertNotIn("--force-restart", self.command())

    def test_queueing_with_redo(self):
        r = self.w.queue_folders([str(self.date)], redo=True)
        self.assertEqual(len(r["queued"]), 1)
        e = self.w.state.get(self.key)
        self.assertIn("--force-restart", e["command"])
        self.assertIn("every well from the beginning", e["detail"])


class ShimTest(Case):
    """The python3 shim sends well commands, and only those, through the gate."""

    def run_shim(self, *args, env=None):
        w = Watcher(JobConfig(work_dir=str(self.root / "work"), watch_dir=str(self.root)),
                    reconcile=False)
        shim = w._python3_shim(sys.executable)
        return subprocess.run([str(shim / "python3"), *args], capture_output=True, text=True,
                              env={**os.environ, **(env or {})}, timeout=60)

    def setUp(self):
        super().setUp()
        self.routine = self.root / "mea" / "mea_analysis_routine.py"
        self.routine.parent.mkdir()
        self.routine.write_text("import sys; print('ROUTINE', *sys.argv[1:])\n")

    def args(self, rec, well="well000", *extra):
        return [str(self.routine)] + super().args(rec, well, *extra)[1:]

    def test_finished_well_is_not_started(self):
        rec = self.recording()
        self.well(rec)
        p = self.run_shim(*self.args(rec))
        self.assertEqual(p.returncode, 0)
        self.assertIn("MEA-BENCH well000: already analysed", p.stdout)
        self.assertNotIn("ROUTINE", p.stdout)

    def test_new_well_runs_as_before(self):
        rec = self.recording()
        p = self.run_shim(*self.args(rec, "well001"))
        self.assertEqual(p.stdout.strip(), "ROUTINE " + " ".join(self.args(rec, "well001")[1:]))

    def test_gate_off_and_other_scripts(self):
        rec = self.recording()
        self.well(rec)
        p = self.run_shim(*self.args(rec), env={"MEA_WELL_GATE": "0"})
        self.assertTrue(p.stdout.startswith("ROUTINE"))
        p = self.run_shim("-c", "print('plain python')")
        self.assertEqual(p.stdout.strip(), "plain python")

    def test_a_broken_gate_still_runs_the_well(self):
        rec = self.recording()
        d = self.well(rec)
        next((d / "checkpoints").iterdir()).write_text("not json")
        p = self.run_shim(*self.args(rec))
        self.assertIn("MEA-BENCH well check skipped", p.stdout)
        self.assertIn("ROUTINE", p.stdout)


R1 = "/nas/Proj/Proj/261117/M07297/Network/000034/data.raw.h5"
R2 = "/nas/Proj/Proj/261117/M08092/Network/000045/data.raw.h5"
# How the 2026-12-04 re-run of 261117 looked, before wells were checked.
OLD_RERUN = (
    started(R1, "well000")
    + "Traceback (most recent call last):\n"
    "UnboundLocalError: local variable 'si_file' referenced before assignment\n"
    "CRITICAL FAILURE in well000: local variable 'si_file' referenced before assignment\n"
    f"[2026-12-04 14:58:33,000] ERROR: Subprocess failed for well000 in {R1}\n"
    + started(R2, "well000")
    + "    file.seek(file_size_bytes - 1)\nOSError: [Errno 22] Invalid argument\n"
    "CRITICAL FAILURE in well000: [Errno 22] Invalid argument\n"
    f"[2026-12-04 14:59:00,000] ERROR: Subprocess failed for well000 in {R2}\n"
    + started(R2, "well001")
    + "    file.seek(file_size_bytes - 1)\nOSError: [Errno 22] Invalid argument\n"
    "CRITICAL FAILURE in well001: [Errno 22] Invalid argument\n"
    f"[2026-12-04 14:59:04,000] ERROR: Subprocess failed for well001 in {R2}\n")
# The same run with the gate.
GATED = (
    launch(R1, "well000")
    + "MEA-BENCH well000: already analysed in an earlier run (2026-12-04T14:55:00); "
      "its results are kept — /out/x\n"
    + launch(R2, "well000")
    + "MEA-BENCH well000: empty recording — 000045 holds no samples (84 KB file), so there "
      "is nothing to analyse. It was probably stopped right after it started.\n"
    + launch(R2, "well001")
    + "MEA-BENCH well001: empty recording — 000045 holds no samples (84 KB file), so there "
      "is nothing to analyse. It was probably stopped right after it started.\n")
REAL_FAILURE = (started(R1, "well001") + "CRITICAL FAILURE in well001: CUDA out of memory\n"
                f"[2026-12-04 15:00:00,000] ERROR: Subprocess failed for well001 in {R1}\n")
SAY = ("1 well(s) were already analysed in an earlier run; their results are kept; "
       "2 well(s) are in an empty recording (000045), so there was nothing to analyse")


class VerdictTest(unittest.TestCase):
    def verdict(self, text):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "driver.log"
            p.write_text(text)
            return Watcher.read_driver_verdict(p)

    def test_old_logs_are_not_all_failures(self):
        self.assertEqual(self.verdict(OLD_RERUN), SAY)

    def test_gated_logs(self):
        self.assertEqual(self.verdict(GATED), SAY)

    def test_real_failures_still_count(self):
        self.assertEqual(self.verdict(GATED + REAL_FAILURE),
                         "1 of 4 well subprocess(es) failed — see the driver log; " + SAY)
        only_bad = "".join(GATED.splitlines(True)[2:4]) + REAL_FAILURE
        self.assertEqual(self.verdict(only_bad),
                         "the driver exited 0 but all 1 well subprocess(es) failed — "
                         "see the driver log")

    def test_a_date_of_empty_recordings_fails(self):
        empty = "".join(GATED.splitlines(True)[2:])
        self.assertEqual(self.verdict(empty), "the driver found no signal to analyse — "
                                              "every recording in this date is empty")


class RunPageTest(unittest.TestCase):
    def outcomes(self, text):
        p = parse_job_log(text, finished=True)
        return [(w["well"], w["outcome"], w["reason"]) for w in p["wells"]], p["counts"]

    def test_old_and_gated_logs_read_the_same(self):
        for text in (OLD_RERUN, GATED):
            rows, counts = self.outcomes(text)
            self.assertEqual([r[:2] for r in rows], [("well000", "earlier"), ("well000", "empty"),
                                                     ("well001", "empty")], text[:40])
            self.assertEqual(counts, {"earlier": 1, "empty": 2})
            self.assertTrue(rows[0][2].startswith("Already analysed"))
            self.assertTrue(rows[1][2].startswith("The recording holds no signal"))

    def test_real_failure_keeps_its_reason(self):
        rows, counts = self.outcomes(GATED + REAL_FAILURE)
        self.assertEqual(rows[-1], ("well001", "failed", "CUDA out of memory"))
        self.assertEqual(counts["failed"], 1)


class TrueCaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "KohlLab" / "Canine" / "Canine" / "261117").mkdir(parents=True)

    def test_spelling_follows_the_folders(self):
        self.assertEqual(true_case(self.root / "kohlLab/canine/Canine/261117"),
                         str(self.root / "KohlLab/Canine/Canine/261117"))
        self.assertEqual(true_case(self.root / "KohlLab"), str(self.root / "KohlLab"))

    def test_what_cannot_be_matched_is_kept(self):
        self.assertEqual(true_case(self.root / "kohllab/missing/x"),
                         str(self.root / "KohlLab/missing/x"))
        (self.root / "kohllab").mkdir()                    # two candidates: leave it
        self.assertEqual(true_case(self.root / "KOHLLAB"), str(self.root / "KOHLLAB"))
        self.assertEqual(true_case("relative/KohlLab"), "relative/KohlLab")

    def test_queue_and_inspect_use_the_real_spelling(self):
        w = Watcher(JobConfig(work_dir=str(self.root / "work"), watch_dir=str(self.root),
                              dry_run=True), reconcile=False)
        typed = str(self.root / "kohlLab/Canine/Canine/261117")
        real = str(self.root / "KohlLab/Canine/Canine/261117")
        self.assertEqual(w.inspect_folders([typed])[0]["path"], real)


if __name__ == "__main__":
    unittest.main()
