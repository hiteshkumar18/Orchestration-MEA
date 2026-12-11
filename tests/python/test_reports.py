"""Reports when only the activity scan was run: the report command accepts the
project, the report builds with an empty Network page, the package tells
Claude what is expected, and a date the watcher finished on its own is
announced for its report (a hand-queued one is reported by its batch)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _path  # noqa: F401
import handoff
from watcher import JOB_ACTIVITY, JobConfig, Watcher

ROOT = Path(__file__).resolve().parents[2]
MAKE_REPORT = ROOT / "orchestration" / "report" / "make_report.py"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "activity_only"
# The report needs pandas, matplotlib and scipy: MEA-Analysis's environment.
REPORT_PY = os.environ.get("MEA_REPORT_PYTHON",
                           str(ROOT.parent / "MEA-Analysis" / ".venv" / "bin" / "python3"))

sys.path.insert(0, str(MAKE_REPORT.parent))
import make_report  # noqa: E402


class ActivityOnlyReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.results = Path(self.tmp.name) / "results"
        self.project = self.results / "Test_Organoids_PVS"
        shutil.copytree(FIXTURE, self.project)

    def run_report(self, *args):
        # A server that is not there: status unknown, so nothing is refused.
        env = dict(os.environ, MEA_STATUS_URL="http://127.0.0.1:9/api/status")
        return subprocess.run([REPORT_PY, str(MAKE_REPORT), *args], capture_output=True,
                              text=True, env=env, timeout=600)

    def test_activity_only_folder_is_a_project(self):
        self.assertTrue(make_report.is_project_dir(self.project))
        self.assertFalse(make_report.is_project_dir(self.project / "ActivityScan"))
        self.assertFalse(make_report.is_project_dir(self.results / "missing"))

    def test_results_folder_names_the_project(self):
        r = self.run_report("--project-dir", str(self.results), "--list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Test_Organoids_PVS", r.stdout + r.stderr)
        self.assertNotIn("ActivityScan", (r.stdout + r.stderr).split("one of:")[-1])

    def test_list_shows_the_scan_dates(self):
        r = self.run_report("--project-dir", str(self.project), "--list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"260821 .* 0 +2")

    @unittest.skipUnless(Path(REPORT_PY).exists(), "needs MEA-Analysis's Python for the report")
    def test_report_builds_without_network_results(self):
        r = self.run_report("--project-dir", str(self.project), "--dates", "260821")
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
        res = json.loads(r.stdout[r.stdout.rfind("\n{") + 1:])
        self.assertEqual((res["network_wells"], res["activity_runs"]), (0, 2))
        self.assertEqual(res["built"], {"260821": True})
        page = Path(res["report"]).read_text()
        self.assertIn("No Network analysis results", page)
        self.assertIn("Test_Organoids_PVS", page)
        self.assertIn("'activity')", page.split("show(location.hash")[1][:200],
                      "an activity-only report should open on the Activity page")
        self.assertTrue((Path(res["report"]).parent / "tables" / "activity_qc.csv").is_file())


    def test_a_failed_report_leaves_no_export_behind(self):
        # The build step cannot run: its folder would be the date's newest export, empty.
        r = self.run_report("--project-dir", str(self.project), "--dates", "260821", "--python", "/bin/false")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FAILED 260821", r.stdout)
        self.assertEqual(list((self.project / "AI_HANDOFF").glob("*_260821")), [])

    @unittest.skipUnless(Path(REPORT_PY).exists(), "needs MEA-Analysis's Python for the report")
    def test_a_blank_plating_date_does_not_stop_the_report(self):
        # Older recordings leave the plating date blank; the report was not built at all.
        for f in (self.project / "ActivityScan").rglob("summary.json"):
            s = json.loads(f.read_text())
            for w in s["wells"]:
                w["plating_date"] = ""
            f.write_text(json.dumps(s))
        r = self.run_report("--project-dir", str(self.project), "--dates", "260821")
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
        res = json.loads(r.stdout[r.stdout.rfind("\n{") + 1:])
        self.assertEqual(res["built"], {"260821": True})
        self.assertNotIn("days in vitro", Path(res["report"]).read_text())

    @unittest.skipUnless(Path(REPORT_PY).exists(), "needs MEA-Analysis's Python for the report")
    def test_a_plating_date_gives_the_days_in_vitro(self):
        r = self.run_report("--project-dir", str(self.project), "--dates", "260821")
        res = json.loads(r.stdout[r.stdout.rfind("\n{") + 1:])
        self.assertIn("7 days in vitro", Path(res["report"]).read_text())

    def test_plating_dates_as_maxwell_writes_them(self):
        from datetime import date
        self.assertEqual(make_report.plating_date("14.8.2026"), date(2026, 8, 14))
        self.assertEqual(make_report.plating_date(" 05.09.23 "), date(2023, 9, 5))
        for blank in ("", " ", "nan", "2023-09-05", None):
            self.assertIsNone(make_report.plating_date(blank))


class ReportListTest(unittest.TestCase):
    """The report each finished date opens: its own, or its page in a report
    of several dates; and a report that could not be built is said to have
    failed, not to be ready."""

    def setUp(self):
        import api
        from unittest import mock
        self.api = api
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "results"
        cfg = mock.Mock(output_dir=str(self.out), resolve_driver_python=lambda: sys.executable)
        p = mock.patch.object(api, "_watcher", mock.Mock(cfg=cfg))
        p.start()
        self.addCleanup(p.stop)

    def page(self, *parts, age=0):
        f = self.out.joinpath(*parts)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("<html></html>")
        t = time.time() - age
        os.utime(f, (t, t))
        return f

    def test_each_date_of_a_report_of_several_has_its_own(self):
        two = ("P", "AI_HANDOFF", "20261208_121903_261120-261127_2dates", "report")
        overview = self.page(*two, "report.html")
        a = self.page(*two, "dates", "261120", "report.html")
        b = self.page(*two, "dates", "261127", "report.html", age=100)
        newer = self.page("P", "AI_HANDOFF", "20261209_090000_261127", "report", "report.html", age=10)
        got = {f"{r['project']}/{r['label']}": r["path"] for r in self.api.api_reports()["reports"]}
        self.assertEqual(got["P/261120"], str(a))
        self.assertEqual(got["P/261127"], str(newer), "the newest report of a date is the one shown")
        self.assertEqual(got["P/261120-261127_2dates"], str(overview))
        for f in (a, b, overview):
            self.assertEqual(str(self.api.api_report_view(str(f)).path), str(f.resolve()))

    def test_a_report_that_could_not_be_built_is_a_failure(self):
        from unittest import mock
        script = self.out / "fake_make_report.py"
        self.out.mkdir(parents=True)
        script.write_text(
            "import json, pathlib, sys\n"
            "h = pathlib.Path(sys.argv[sys.argv.index('--project-dir') + 1]) / 'AI_HANDOFF' / 'x_231113'\n"
            "(h / 'report').mkdir(parents=True)\n"
            "print('FAILED 231113: ValueError: invalid literal for int()')\n"
            "print(json.dumps({'report': str(h / 'report' / 'report.html'), 'folder': str(h),\n"
            "                  'dates': ['231113'], 'built': {'231113': False}, 'network_wells': 6,\n"
            "                  'activity_runs': 0, 'built_at': ''}, indent=2))\n"
            "sys.exit(1)\n")
        pdir = self.out / "CDKL5"
        pdir.mkdir()
        with mock.patch.object(self.api, "REPORT_SCRIPT", script):
            with self.assertRaises(RuntimeError) as cm:
                self.api._build_package(pdir, ["231113"], "")
        self.assertIn("the report for 231113 could not be built", str(cm.exception))
        self.assertIn("ValueError", str(cm.exception))


class PromptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pkg = Path(self.tmp.name)

    def prompt(self, net, act, built=None):
        return handoff.write_prompt(self.pkg, project="P", dates=["260821"], network_wells=net,
                                    activity_runs=act, built=built or {"260821": True},
                                    results_dir="/r", input_dir="/in").read_text()

    def test_activity_only_says_it_is_expected(self):
        t = self.prompt(0, 6)
        self.assertIn("Activity scan only", t)
        self.assertIn("do not ask about it", t)
        self.assertIn("already built", t)
        self.assertIn("21 Aug 2026", t)

    def test_both_analyses(self):
        t = self.prompt(14, 5)
        self.assertIn("Network analysis (14 wells) and Activity scan (5 scans)", t)

    def test_failed_build_is_named(self):
        self.assertIn("could not be built:** 260821", self.prompt(0, 6, {"260821": False}))


class DateFinishedTest(unittest.TestCase):
    """Watched dates are announced for their report once their last job ends;
    dates queued by hand are left to their batch, so nothing is reported twice."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.watch = root / "watch"
        self.watch.mkdir()
        self.events = []
        cfg = JobConfig(work_dir=str(root / "work"), watch_dir=str(self.watch),
                        run_network=False, run_activity=True, queue_poll_seconds=1)
        self.w = Watcher(cfg, on_event=lambda k, d: self.events.append((k, d)), reconcile=False)
        self.w.build_command = lambda run_dir, job: [sys.executable, "-c", "pass"]
        self.w.jobs_for = lambda run_dir, max_age=0: [JOB_ACTIVITY]

    def finished(self):
        return [d["folder"] for k, d in self.events if k == "date_finished"]

    def wait_done(self, d):
        key = self.w.state_key(d.resolve(), JOB_ACTIVITY)
        end = time.time() + 30
        while time.time() < end and self.w.state.status(key) not in ("done", "failed"):
            time.sleep(0.2)
        time.sleep(0.5)

    def test_watched_date_is_announced(self):
        d = self.watch / "260821"
        d.mkdir()
        self.w.dispatch(d, JOB_ACTIVITY)
        self.wait_done(d)
        self.assertEqual(self.finished(), [str(d.resolve())])

    def test_hand_queued_date_is_left_to_its_batch(self):
        d = self.watch / "260822"
        d.mkdir()
        batches = []
        self.w.queue_folders([str(d)], on_complete=batches.append)
        self.wait_done(d)
        self.assertEqual(self.finished(), [])
        self.assertTrue(self.w.batches()[0]["finished"])


if __name__ == "__main__":
    unittest.main()
