"""Stopping the bench (a restart, a deploy) must not lose or fail anything.

Before, systemd's SIGTERM reached the jobs before the bench knew it was
stopping: two activity scans were recorded "failed (signal 15)" and stayed so, a
first-look build was recorded failed, a standard report was lost with a
half-made export left behind, and for the minute systemd waited the bench went
on starting new dates. Now the bench notes the shutdown the moment the signal
arrives, ends its own children, and leaves their records in flight for the next
start, which carries them on.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _path  # noqa: F401
import api
import first_look
import handoff
import lifecycle
import slurm_backend
import watcher as watcher_mod
from watcher import JOB_ACTIVITY, JOB_NETWORK, JobConfig, Watcher

ROOT = Path(__file__).resolve().parents[2]
MAKE_REPORT = ROOT / "orchestration" / "report" / "make_report.py"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "activity_only"
REPORT_PY = os.environ.get("MEA_REPORT_PYTHON",
                           str(ROOT.parent / "MEA-Analysis" / ".venv" / "bin" / "python3"))

# A job that starts a child of its own and waits: both must be gone after a shutdown.
FAMILY = ("import subprocess, sys, time\n"
          "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
          "print('KIDPID', kid.pid, flush=True)\n"
          "time.sleep(120)\n")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:   # a zombie is gone for this purpose
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


class ShutdownCase(unittest.TestCase):
    def setUp(self):
        lifecycle.SHUTDOWN.clear()
        self.addCleanup(lifecycle.SHUTDOWN.clear)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def wait_for(self, cond, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.1)
        return False


class LifecycleTest(ShutdownCase):
    def test_second_signal_while_logging_does_not_reenter_the_logger(self):
        from unittest.mock import patch
        with patch.object(lifecycle.LOG, "warning") as log:
            def second_signal(*_):
                self.assertTrue(lifecycle.SHUTDOWN.is_set())
                lifecycle.begin_shutdown("again")
            log.side_effect = second_signal
            lifecycle.begin_shutdown("first")
            log.assert_called_once()

    def test_run_returns_what_the_child_wrote(self):
        rc, out, err = lifecycle.run([sys.executable, "-c", "import sys; print('out'); "
                                      "print('err', file=sys.stderr); sys.exit(3)"], timeout=30)
        self.assertEqual((rc, out.strip(), err.strip()), (3, "out", "err"))
        self.assertEqual(lifecycle.wait_for_children(0), [])

    def test_a_shutdown_ends_the_child_and_everything_it_started(self):
        pidfile = self.root / "kid"
        code = FAMILY.replace("print('KIDPID', kid.pid, flush=True)",
                              f"open({str(pidfile)!r}, 'w').write(str(kid.pid))")
        got = {}

        def run():
            try:
                lifecycle.run([sys.executable, "-c", code], timeout=60)
            except lifecycle.ShutdownCut as exc:
                got["cut"] = exc
        import threading
        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(self.wait_for(lambda: pidfile.exists() and pidfile.read_text()))
        kid = int(pidfile.read_text())
        lifecycle.begin_shutdown("test")
        t.join(30)
        self.assertIn("cut", got)
        self.assertTrue(self.wait_for(lambda: not alive(kid), 15), "the grandchild outlived the shutdown")

    def test_nothing_starts_during_a_shutdown(self):
        lifecycle.begin_shutdown("test")
        with self.assertRaises(lifecycle.ShutdownCut):
            lifecycle.run(["true"], timeout=5)

    def test_a_timeout_keeps_what_was_written(self):
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            lifecycle.run([sys.executable, "-c", "print('half way', flush=True); "
                           "import time; time.sleep(60)"], timeout=1.5)
        self.assertIn("half way", caught.exception.stdout)

    def test_a_signal_without_a_shutdown_is_a_failure(self):
        with mock.patch.object(lifecycle, "GRACE_SECONDS", 0.2):
            self.assertFalse(lifecycle.ended_by_shutdown(-15))
            self.assertFalse(lifecycle.ended_by_shutdown(1))
            lifecycle.begin_shutdown("test")
            self.assertTrue(lifecycle.ended_by_shutdown(-15))
            self.assertTrue(lifecycle.ended_by_shutdown(143), "caught SIGTERM and exited")
            self.assertFalse(lifecycle.ended_by_shutdown(0))

    def test_a_child_that_catches_the_signal_is_cut_too(self):
        # As systemd does it: the child gets SIGTERM at the same moment as the bench,
        # and exits 143 from its own handler (make_report did; it was recorded failed).
        script = "trap 'exit 143' TERM; sleep 60 & wait"
        got = {}

        def run():
            try:
                got["rc"] = lifecycle.run(["bash", "-c", script], timeout=60)
            except lifecycle.ShutdownCut:
                got["cut"] = True
        import threading
        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(self.wait_for(lambda: lifecycle._children))
        child = next(iter(lifecycle._children))
        time.sleep(0.3)
        os.killpg(child.pid, signal.SIGTERM)
        time.sleep(0.2)
        lifecycle.begin_shutdown("test")
        t.join(30)
        self.assertEqual(got, {"cut": True})


class WatcherCase(ShutdownCase):
    def setUp(self):
        super().setUp()
        self.watch = self.root / "watch"
        self.watch.mkdir()

    def make(self, **kw):
        kw.setdefault("work_dir", str(self.root / "work"))
        kw.setdefault("watch_dir", str(self.watch))
        kw.setdefault("gpu_cooldown_seconds", 0)
        kw.setdefault("queue_poll_seconds", 1)
        kw.setdefault("kill_grace_seconds", 2)
        kw.setdefault("memory_limit_gb", -1)
        out = kw.pop("output_dir", None)
        w = Watcher(JobConfig(**kw), reconcile=False)
        w.cfg.driver_options["skip_spikesorting"] = True
        if out:
            w.cfg.driver_options["output_dir"] = out
        w.preflight = lambda: {"ok": True}
        return w

    def date(self, name):
        d = self.watch / name / "M00001" / "Network" / "000001"
        d.mkdir(parents=True)
        (d / "data.raw.h5").write_bytes(b"")
        return self.watch / name


class WatcherShutdownTest(WatcherCase):
    def test_a_job_the_shutdown_ends_stays_in_flight(self):
        w = self.make()
        d = self.date("260916")
        key = w.state_key(d.resolve(), JOB_NETWORK)
        log = self.root / "job.log"
        finished = []
        w._batch_finished = lambda k: finished.append(k)
        w._date_finished = lambda k: finished.append(k)
        import threading
        t = threading.Thread(target=w._run_job,
                             args=(d, JOB_NETWORK, key, [sys.executable, "-c", FAMILY], log))
        t.start()
        self.addCleanup(t.join, 40)
        self.addCleanup(lifecycle.begin_shutdown, "cleanup")
        self.assertTrue(self.wait_for(lambda: "KIDPID" in log.read_text() if log.exists() else False))
        kid = int(log.read_text().split("KIDPID ")[1].split()[0])
        lifecycle.begin_shutdown("test")
        t.join(40)
        self.assertFalse(t.is_alive())
        e = w.state.all()[key]
        self.assertEqual(e["status"], "running", e)
        self.assertNotIn("error", {k for k, v in e.items() if v})
        self.assertEqual(finished, [], "a job cut by the shutdown closed its batch")
        self.assertTrue(self.wait_for(lambda: not alive(kid), 15))

    def test_signal_15_at_the_same_moment_as_the_bench_is_not_a_failure(self):
        # systemd (KillMode=control-group) signals the children with the bench.
        w = self.make()
        d = self.date("260917")
        key = w.state_key(d.resolve(), JOB_ACTIVITY)
        script = "import os, signal, time; time.sleep(0.5); os.kill(os.getpid(), signal.SIGTERM)"
        with mock.patch.object(lifecycle, "GRACE_SECONDS", 5):
            import threading
            threading.Timer(1.0, lifecycle.begin_shutdown, args=("test",)).start()
            w._run_job(d, JOB_ACTIVITY, key, [sys.executable, "-c", script], self.root / "a.log")
        self.assertEqual(w.state.all()[key]["status"], "running")

    def test_signal_15_without_a_shutdown_is_still_a_failure(self):
        w = self.make()
        d = self.date("260918")
        key = w.state_key(d.resolve(), JOB_ACTIVITY)
        script = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"
        with mock.patch.object(lifecycle, "GRACE_SECONDS", 0.2):
            w._run_job(d, JOB_ACTIVITY, key, [sys.executable, "-c", script], self.root / "a.log")
        e = w.state.all()[key]
        self.assertEqual(e["status"], "failed")
        self.assertIn("signal 15", e["error"])

    def test_nothing_new_starts_once_shutting_down(self):
        w = self.make()
        d = self.date("260919")
        key = w.state_key(d.resolve(), JOB_NETWORK)
        lifecycle.begin_shutdown("test")
        started = self.root / "started"
        w._run_job(d, JOB_NETWORK, key, [sys.executable, "-c", f"open({str(started)!r}, 'w')"],
                   self.root / "n.log")
        self.assertEqual(w.state.all()[key]["status"], "running")
        self.assertFalse(started.exists())

    def test_a_date_waiting_in_line_is_left_in_line(self):
        w = self.make(max_concurrent_network=1)
        a, b = self.date("260920"), self.date("260921")
        w.build_command = lambda run_dir, job: [sys.executable, "-c", "import time; time.sleep(60)"]
        res = w.queue_folders([str(a), str(b)])
        ka, kb = (q["key"] for q in res["queued"])
        self.assertTrue(self.wait_for(lambda: "running" in (w.state.status(ka), w.state.status(kb))))
        lifecycle.begin_shutdown("test")
        self.assertTrue(self.wait_for(lambda: w.slots_in_use(JOB_NETWORK) == 0, 40))
        for k in (ka, kb):
            self.assertIn(w.state.status(k), Watcher.IN_FLIGHT, w.state.all()[k])
        self.assertFalse(w.batches()[0]["finished"])

    def test_the_old_projects_feeder_stops_starting_dates(self):
        import backfill
        feeder = backfill.Feeder.__new__(backfill.Feeder)
        with mock.patch.object(backfill.Feeder, "paused_by", new_callable=mock.PropertyMock,
                               return_value=None):
            lifecycle.begin_shutdown("test")
            self.assertEqual(feeder.blocked(SimpleNamespace(cfg=None)), "the bench is shutting down")


class ScratchTest(WatcherCase):
    def staged(self, name):
        out = self.root / "out"
        out.mkdir(exist_ok=True)
        w = self.make(output_dir=str(out), stage_locally=True, stage_min_free_gb=0,
                      scratch_dir=str(self.root / "scratch"))
        w._staging_estimate_gb = lambda run_dir: 0
        d = self.date(name)
        local, _ = w._stage_in(d)
        made = local / "P" / name / "well000.txt"
        made.parent.mkdir(parents=True)
        made.write_text("finished before the restart")
        return w, d, local, out

    def next_start(self, d, out):
        w2 = self.make(output_dir=str(out), stage_locally=True, stage_min_free_gb=0,
                       scratch_dir=str(self.root / "scratch"))
        w2._staging_estimate_gb = lambda run_dir: 0
        self.assertIsNotNone(w2._stage_in(d))
        return w2

    def test_staged_results_are_left_and_copied_back_at_the_next_start(self):
        w, d, local, out = self.staged("260922")
        self.assertTrue(w._left_mark(local).exists(), "marked from the start")
        w._leave_on_scratch(d, local)
        self.assertNotIn(str(local), w._stage_reserved)
        self.assertFalse((out / "P").exists(), "copied at the shutdown")
        w2 = self.next_start(d, out)
        self.assertEqual((out / "P" / "260922" / "well000.txt").read_text(),
                         "finished before the restart")
        self.assertTrue(w2._left_mark(local).exists(), "marked again for this run")

    def test_after_a_crash_too(self):
        # No shutdown at all (SIGKILL, power loss): the mark made at staging is enough.
        w, d, local, out = self.staged("260928")
        self.next_start(d, out)
        self.assertTrue((out / "P" / "260928" / "well000.txt").is_file())

    def test_a_finished_copy_back_takes_the_mark_away(self):
        w, d, local, out = self.staged("260929")
        self.assertTrue(w._stage_out(d, local))
        self.assertFalse(w._left_mark(local).exists())
        self.assertFalse(local.exists())

    def test_results_that_cannot_be_copied_back_are_kept(self):
        w = self.make(output_dir=str(self.root / "out"), stage_locally=True,
                      scratch_dir=str(self.root / "scratch"))
        d = self.date("260923")
        local = w._scratch_root() / w.cfg.project_of(d) / d.name
        (local / "P").mkdir(parents=True)
        (local / "P" / "w.txt").write_text("x")
        w._left_mark(local).touch()
        with mock.patch.object(w, "_mirror", side_effect=OSError("mount gone")):
            self.assertIsNone(w._stage_in(d))
        self.assertTrue((local / "P" / "w.txt").exists())
        self.assertTrue(w._left_mark(local).exists())


class ResumeTest(WatcherCase):
    def test_a_cut_batch_is_carried_on_with_its_finished_dates(self):
        w = self.make()
        a, b = self.date("260924"), self.date("260925")
        ka, kb = (w.state_key(x.resolve(), JOB_NETWORK) for x in (a, b))
        w.state.update(ka, status="done", job=JOB_NETWORK, batch="batch-1-1", started_by="Ana",
                       batch_report=True)
        w.state.update(kb, status="running", job=JOB_NETWORK, batch="batch-1-1", started_by="Ana",
                       batch_report=True, dispatched_at="2026-12-10T20:00:00")
        w2 = Watcher(w.cfg, reconcile=True)
        self.assertEqual(w2.state.status(kb), "interrupted")
        queued = []
        report = mock.Mock()
        with mock.patch.object(w2, "dispatch", lambda *a, **k: queued.append(k.get("batch"))):
            w2.resume_interrupted(report=report)
        self.assertEqual(queued, ["batch-1-1"])
        batch = w2._batches["batch-1-1"]
        self.assertEqual(batch["keys"], {ka, kb})
        self.assertEqual(batch["pending"], {kb})
        self.assertIs(batch["on_complete"], report, "carried on, it was never reported")

    def test_a_batch_queued_without_a_report_is_carried_on_without_one(self):
        w = self.make()
        d = self.date("260927")
        k = w.state_key(d.resolve(), JOB_NETWORK)
        w.state.update(k, status="queued", job=JOB_NETWORK, batch="batch-2-1", batch_report=False)
        w2 = Watcher(w.cfg, reconcile=True)
        with mock.patch.object(w2, "dispatch", lambda *a, **k: None):
            w2.resume_interrupted(report=mock.Mock())
        self.assertIsNone(w2._batches["batch-2-1"]["on_complete"])

    def test_the_batch_is_kept_with_each_run(self):
        w = self.make(dry_run=True)
        d = self.date("260926")
        res = w.queue_folders([str(d)], on_complete=lambda b: None)
        e = w.state.get(res["queued"][0]["key"])
        self.assertEqual((e["batch"], e["batch_report"]), (res["batch"], True))


class ClusterTest(unittest.TestCase):
    def test_a_killed_client_may_have_submitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = Path(tmp) / "client"
            client.write_text("#!/bin/sh\nkill -TERM $$\n")
            client.chmod(0o755)
            with self.assertRaises(slurm_backend.SlurmError) as caught:
                slurm_backend.SlurmClient(str(client)).status("1")
            self.assertTrue(caught.exception.uncertain)


class FirstLookTest(ShutdownCase):
    def setUp(self):
        super().setUp()
        self.code = self.root / "MEA_Bench_Reports"
        self.reports = self.root / "reports"
        self.code.mkdir()
        self.reports.mkdir()
        self.env = self.root / "tower.env"
        self.env.write_text(f"REPORTS_ROOT={self.reports}\n")
        self.seen = self.root / "seen"
        (self.code / "run.sh").write_text(f"""#!/bin/bash
env | grep -E '^(MEA_REPO|BENCH_RESULTS_ROOT|REPORTS_ROOT)=' >> {self.seen}
[ -f {self.root}/slow ] && sleep 60
mkdir -p {self.reports}/$2 && echo ok > {self.reports}/$2/report.html
echo {self.reports}/$2/report.html
""")
        self.cfg = SimpleNamespace(first_look=True, first_look_dir=str(self.code),
                                   first_look_config=str(self.env), first_look_python="")

    def queue(self):
        return first_look.FirstLook(self.root / "work", lambda: self.cfg)

    def state(self, fl, p):
        return fl.snapshot().get(p, {}).get("state")

    def test_a_build_the_shutdown_ends_is_built_at_the_next_start(self):
        (self.root / "slow").touch()
        fl = self.queue()
        fl.request("P1", "test")
        self.assertTrue(self.wait_for(lambda: self.seen.exists()))
        lifecycle.begin_shutdown("test")
        self.assertTrue(self.wait_for(lambda: fl._thread is None, 30))
        self.assertEqual(self.state(fl, "P1"), "running")
        saved = json.loads((self.root / "work" / "state.json").read_text())
        self.assertNotIn("failed", json.dumps(saved))

        lifecycle.SHUTDOWN.clear()
        (self.root / "slow").unlink()
        again = self.queue()
        self.assertTrue(self.wait_for(lambda: self.state(again, "P1") == "done"))

    def test_switched_on_again_it_builds_what_was_waiting(self):
        # Left waiting by a restart while the reports were switched off.
        (self.root / "work").mkdir()
        (self.root / "work" / "state.json").write_text(json.dumps({"P2": {"state": "queued"}}))
        self.cfg.first_look = False
        fl = self.queue()
        time.sleep(0.5)
        self.assertEqual(self.state(fl, "P2"), "queued")
        self.cfg.first_look = True
        fl.kick()
        self.assertTrue(self.wait_for(lambda: self.state(fl, "P2") == "done"))

    def test_the_bench_environment_does_not_override_the_report_config(self):
        with mock.patch.dict(os.environ, {"MEA_REPO": "/elsewhere", "REPORTS_ROOT": "/elsewhere"}):
            fl = self.queue()
            fl.request("P3", "test")
            self.assertTrue(self.wait_for(lambda: self.state(fl, "P3") == "done"))
        self.assertNotIn("/elsewhere", self.seen.read_text())


class PendingReportTest(ShutdownCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(api, "WORK_DIR", self.root)
        p.start()
        self.addCleanup(p.stop)

    def pending(self):
        return api._pending_read()

    def test_a_report_cut_by_the_shutdown_is_made_at_the_next_start(self):
        calls = []

        def cut(folders, label="", skip=None, on_project=None):
            calls.append(set(skip or ()))
            on_project("P1")                       # P1 made, then the shutdown
            raise lifecycle.ShutdownCut("test")
        with mock.patch.object(api, "_make_handoff", cut):
            api._report_folders(["/w/P1/260101", "/w/P2/260101"], "test")
        (rid, e), = self.pending().items()
        self.assertEqual(e["done"], ["P1"])

        def made(folders, label="", skip=None, on_project=None):
            calls.append(set(skip or ()))
            return {"prompt": "PROMPT.md"}
        with mock.patch.object(api, "_make_handoff", made):
            api._resume_pending_reports()
        self.assertEqual(calls, [set(), {"P1"}], "P1 was made twice")
        self.assertEqual(self.pending(), {})

    def test_a_report_that_fails_on_its_own_is_not_retried_forever(self):
        with mock.patch.object(api, "_make_handoff", side_effect=RuntimeError("no results")):
            api._report_folders(["/w/P1/260101"], "test")
        self.assertEqual(self.pending(), {})

    def test_a_damaged_list_is_ignored(self):
        (self.root / "pending_reports.json").write_text('{"x": {"folders": "oops"}, "y": 3}')
        self.assertEqual(self.pending(), {})
        (self.root / "pending_reports.json").write_text("not json")
        self.assertEqual(self.pending(), {})


class AbandonedExportTest(ShutdownCase):
    def export(self, name, who):
        hdir = self.root / "AI_HANDOFF" / name
        (hdir / "report").mkdir(parents=True)
        (hdir / handoff.INCOMPLETE).write_text(json.dumps(who))
        return hdir

    def test_a_half_made_export_is_put_aside(self):
        dead = subprocess.Popen(["true"])
        dead.wait()
        host, boot = handoff.socket.gethostname(), handoff._boot_id()
        gone = self.export("20261211_010000_231020",
                           {"host": host, "boot": boot, "pid": dead.pid, "started": "1"})
        rebooted = self.export("20261211_010001_231020",
                               {"host": host, "boot": "an earlier boot", "pid": os.getpid(),
                                "started": handoff._started(os.getpid())})
        mine = self.export("20261211_010002_231020", {})
        handoff.mark_incomplete(mine)
        elsewhere = self.export("20261211_010003_231020",
                                {"host": "labtower2", "boot": "x", "pid": 1, "started": "1"})
        finished = self.root / "AI_HANDOFF" / "20261211_010004_231020"
        finished.mkdir()
        moved = handoff.put_aside_abandoned([self.root / "AI_HANDOFF"])
        self.assertEqual(sorted(p.name for p in moved), [gone.name, rebooted.name])
        self.assertTrue((self.root / "AI_HANDOFF" / "older" / gone.name / "report").is_dir())
        for kept in (mine, elsewhere, finished):
            self.assertTrue(kept.is_dir(), kept.name)
        handoff.mark_complete(mine)
        self.assertFalse((mine / handoff.INCOMPLETE).exists())


@unittest.skipUnless(Path(REPORT_PY).exists(), "needs MEA-Analysis's Python for the report")
class HalfMadeExportTest(ShutdownCase):
    def test_an_export_ended_part_way_is_removed(self):
        project = self.root / "results" / "Test_Organoids_PVS"
        shutil.copytree(FIXTURE, project)
        slow = self.root / "slowpy"
        slow.write_text("#!/bin/sh\nsleep 60\n")
        slow.chmod(0o755)
        env = dict(os.environ, MEA_STATUS_URL="http://127.0.0.1:9/api/status")
        proc = subprocess.Popen([REPORT_PY, str(MAKE_REPORT), "--project-dir", str(project),
                                 "--dates", "260821", "--python", str(slow)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertTrue(self.wait_for(lambda: list((project / "AI_HANDOFF").glob("*_260821/MANIFEST.json"))))
        lifecycle.end(proc)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(list((project / "AI_HANDOFF").glob("*_260821")), [])


if __name__ == "__main__":
    unittest.main()
