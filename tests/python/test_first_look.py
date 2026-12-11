"""First-look report: the bench runs MEA_Bench_Reports' `run.sh all PROJECT` after
each AI_HANDOFF export, one project at a time. A fake run.sh stands in for the
report: exit 0 ends with the path to report.html, exit 2 is a configuration or
input problem, and asking again while it is being built builds it once more.
The report's files are served only from under REPORTS_ROOT/<project>."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _path  # noqa: F401
import api
import first_look

ANALYSED = api._analysed_dates   # the real one; ApiTest swaps it out
from fastapi import HTTPException


def write_run_sh(folder: Path, body: str) -> None:
    (folder / "run.sh").write_text("#!/bin/bash\n" + body)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.reports = self.tmp / "mea_reports"
        self.code = self.tmp / "MEA_Bench_Reports"
        self.results = self.tmp / "MEA_Analysis"
        for d in (self.reports, self.code, self.results / "P1", self.results / "P2"):
            d.mkdir(parents=True)
        self.env = self.tmp / "tower.env"
        self.env.write_text(f"# test tower\nBENCH_RESULTS_ROOT={self.results}\nREPORTS_ROOT={self.reports}\n")
        self.calls = self.tmp / "calls.txt"
        # The fake report: records how it was called, writes report.html, ends with its path.
        write_run_sh(self.code, f"""
echo "$* REPORT_PYTHON=$REPORT_PYTHON" >> {self.calls}
[ -f {self.tmp}/hold ] && while [ ! -f {self.tmp}/go ]; do sleep 0.05; done
mkdir -p {self.reports}/$2 && echo "<p>$2</p>" > {self.reports}/$2/report.html
echo "building $2"
echo {self.reports}/$2/report.html
""")
        self.cfg = SimpleNamespace(first_look=True, first_look_dir=str(self.code),
                                   first_look_config=str(self.env), first_look_python="",
                                   output_dir=str(self.results), activity_out="", save=lambda path: None)

    def queue(self):
        return first_look.FirstLook(self.tmp / "work" / "first_look", lambda: self.cfg)

    def wait(self, fl, project, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            e = fl.snapshot().get(project, {})
            if e.get("state") not in ("queued", "running"):
                return e
            time.sleep(0.05)
        self.fail(f"{project} still {fl.snapshot().get(project)}")

    def called(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []


class QueueTest(Fixture):
    def test_built_report_ends_with_its_path(self):
        self.cfg.first_look_python = "/usr/bin/python3"
        fl = self.queue()
        self.assertEqual(fl.request("P1", "after the AI_HANDOFF export"), "queued")
        e = self.wait(fl, "P1")
        self.assertEqual(e["state"], "done", e)
        self.assertEqual(e["report"], str(self.reports / "P1" / "report.html"))
        self.assertEqual(self.called(), [f"all P1 --config {self.env} REPORT_PYTHON=/usr/bin/python3"])
        self.assertIn("building P1", fl.log_path("P1").read_text())

    def test_exit_2_is_a_configuration_or_input_problem(self):
        write_run_sh(self.code, "echo 'no AI_HANDOFF export for P1' >&2\nexit 2\n")
        fl = self.queue()
        fl.request("P1", "test")
        e = self.wait(fl, "P1")
        self.assertEqual((e["state"], e["exit"]), ("failed", 2))
        self.assertEqual(e["error"], "Configuration or input problem: no AI_HANDOFF export for P1")

    def test_success_without_a_report_path_is_a_failure(self):
        write_run_sh(self.code, "echo done\n")
        fl = self.queue()
        fl.request("P1", "test")
        e = self.wait(fl, "P1")
        self.assertEqual(e["state"], "failed")
        self.assertIn("did not end with the path", e["error"])

    def test_asked_again_while_building_builds_once_more(self):
        (self.tmp / "hold").touch()
        fl = self.queue()
        fl.request("P1", "first export")
        for _ in range(100):
            if fl.snapshot()["P1"]["state"] == "running":
                break
            time.sleep(0.05)
        self.assertEqual(fl.request("P1", "second export"), "again")
        self.assertEqual(fl.request("P1", "third export"), "again", "asking twice still means once more")
        (self.tmp / "go").touch()
        time.sleep(0.2)
        e = self.wait(fl, "P1")
        self.assertEqual(e["state"], "done")
        self.assertEqual(len(self.called()), 2, "built once, then once more for the later exports")

    def test_one_project_at_a_time_in_order(self):
        fl = self.queue()
        fl.request("P2", "a")
        fl.request("P1", "b")
        self.wait(fl, "P2")
        self.wait(fl, "P1")
        self.assertEqual([c.split()[1] for c in self.called()], ["P2", "P1"])

    def test_a_restart_asks_again_for_what_was_waiting_or_building(self):
        state = self.tmp / "work" / "first_look" / "state.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({"P1": {"state": "running", "requested": "2026-12-10T10:00:00"},
                                     "P2": {"state": "done", "report": "/x/report.html"}}))
        fl = self.queue()
        e = self.wait(fl, "P1")
        self.assertEqual(e["state"], "done")
        self.assertEqual([c.split()[1] for c in self.called()], ["P1"], "P2 was finished: left alone")

    def test_switched_off_before_it_started(self):
        self.cfg.first_look = False
        fl = self.queue()
        fl.request("P1", "test")
        self.assertEqual(self.wait(fl, "P1")["state"], "off")
        self.assertEqual(self.called(), [])

    def test_the_report_reads_the_folders_the_bench_analysed(self):
        # Raw data where the report would not look: <nas>/<lab>/<P>/<P>/<date>, and one date elsewhere.
        nas = self.tmp / "nas"
        a, b = nas / "KohlLab" / "P1" / "P1" / "261023", nas / "kohlLab" / "P1" / "P1" / "261117"
        for d in (a, b):
            d.mkdir(parents=True)
        write_run_sh(self.code, f"""
ls -l $RAW_DATA_ROOT/$2/$2 > {self.tmp}/seen.txt
mkdir -p {self.reports}/$2 && echo x > {self.reports}/$2/report.html
echo {self.reports}/$2/report.html
""")
        fl = first_look.FirstLook(self.tmp / "work" / "first_look", lambda: self.cfg,
                                  lambda p: {"261023": str(a), "261117": str(b)} if p == "P1" else {})
        stale = self.tmp / "work" / "first_look" / "raw" / "P1" / "P1" / "P1" / "240101"
        stale.parent.mkdir(parents=True)
        stale.symlink_to(nas)
        fl.request("P1", "test")
        self.assertEqual(self.wait(fl, "P1")["state"], "done")
        seen = (self.tmp / "seen.txt").read_text()
        self.assertIn(f"261023 -> {a}", seen)
        self.assertIn(f"261117 -> {b}", seen)
        self.assertNotIn("240101", seen, "links from an earlier build are replaced")
        self.assertTrue(a.is_dir() and b.is_dir() and nas.is_dir(), "only links are removed")
        fl.request("P2", "test")
        self.assertEqual(self.wait(fl, "P2")["state"], "done", "no analysed dates: the configured root")

    def test_a_project_is_never_a_path(self):
        fl = self.queue()
        for bad in ("", "..", "a/b", "../P1"):
            with self.assertRaises(ValueError):
                fl.request(bad, "test")

    def test_problems_name_what_is_missing(self):
        self.assertEqual(first_look.problems(self.cfg), [])
        self.cfg.first_look_dir = str(self.tmp)
        self.cfg.first_look_python = "/no/such/python"
        errs = " ".join(first_look.problems(self.cfg))
        self.assertIn("run.sh", errs)
        self.assertIn("/no/such/python", errs)
        self.env.write_text("RAW_DATA_ROOT=/x\n")
        self.cfg.first_look_dir = str(self.code)
        self.assertIn("REPORTS_ROOT", " ".join(first_look.problems(self.cfg)))


class ApiTest(Fixture):
    def setUp(self):
        super().setUp()
        self.audit = []
        for name, value in (("_watcher", SimpleNamespace(cfg=self.cfg)),
                            ("_first_look", None),
                            ("_analysed_dates", lambda project: {}),
                            ("WORK_DIR", self.tmp / "work"),
                            ("CONFIG_PATH", self.tmp / "work" / "job.json"),
                            ("_audit", lambda req, action, detail="": self.audit.append((action, detail)))):
            p = mock.patch.object(api, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_analysed_dates_take_the_newest_analysis_of_each_date(self):
        nas = self.tmp / "nas"
        old_copy, new_copy, other = (nas / "a" / "P1" / "240101", nas / "b" / "P1" / "240101",
                                     nas / "a" / "P1" / "240108")
        for d in (old_copy, new_copy, other, nas / "a" / "P1" / "P1"):
            d.mkdir(parents=True)
        history = mock.Mock(list=lambda **kw: {"runs": [
            {"folder": str(old_copy), "completed_at": "2026-12-01T10:00:00"},
            {"folder": str(nas / "a" / "P1" / "P1"), "completed_at": "2026-12-01T11:00:00"}]})
        state = mock.Mock(all=lambda: {f"{new_copy}::network": {"status": "done", "completed_at": "2026-12-05T10:00:00"},
                                       f"{other}::network": {"status": "failed"}})
        feeder = mock.Mock(db=mock.Mock(list=lambda **kw: {"dates": [
            {"path": str(other), "updated": "2026-12-02T00:00:00"}, {"path": "/nowhere/P1/240115"}]}))
        with mock.patch.object(api, "_watcher", SimpleNamespace(cfg=self.cfg, history=history, state=state)), \
             mock.patch.object(api, "get_feeder", lambda: feeder):
            dates = ANALYSED("P1")
        self.assertEqual(dates, {"240101": str(new_copy), "240108": str(other)},
                         "newest of the two copies; not a project folder; not a folder that is not there")

    def test_the_export_queues_the_report_only_when_switched_on(self):
        self.cfg.first_look = False
        api._first_look_after_export("P1")
        self.assertEqual(api.get_first_look().snapshot(), {})
        self.cfg.first_look = True
        api._first_look_after_export("P1")
        e = self.wait(api.get_first_look(), "P1")
        self.assertEqual(e["state"], "done")
        row = api.api_first_look()["projects"][0]
        self.assertEqual(row["url"], "/api/first-look/view/P1/report.html")

    def test_settings_switch_on_only_when_everything_is_there(self):
        payload = api.FirstLookSettings(enabled=True, dir=str(self.tmp), config=str(self.env))
        with self.assertRaises(HTTPException) as cm:
            api.api_first_look_settings(payload, None)
        self.assertIn("run.sh", " ".join(cm.exception.detail["errors"]))
        r = api.api_first_look_settings(api.FirstLookSettings(enabled=True, dir=str(self.code),
                                                              config=str(self.env)), None)
        self.assertTrue(r["enabled"])
        self.assertEqual(r["reports_root"], str(self.reports))
        self.assertEqual(self.audit[-1][0], "saved the first-look report settings")

    def test_reports_inside_the_bench_results_are_refused(self):
        self.env.write_text(f"REPORTS_ROOT={self.results}/reports\n")
        with self.assertRaises(HTTPException) as cm:
            api.api_first_look_settings(api.FirstLookSettings(enabled=True, dir=str(self.code),
                                                              config=str(self.env)), None)
        self.assertIn("inside the Bench results", cm.exception.detail["errors"][0])

    def test_run_now_checks_the_project(self):
        with self.assertRaises(HTTPException) as cm:
            api.api_first_look_run(api.FirstLookRun(project="../P1"), None)
        self.assertEqual(cm.exception.status_code, 400)
        with self.assertRaises(HTTPException) as cm:
            api.api_first_look_run(api.FirstLookRun(project="P9"), None)
        self.assertEqual(cm.exception.status_code, 404)
        r = api.api_first_look_run(api.FirstLookRun(project="P2"), None)
        self.assertEqual(r["result"], "queued")
        self.assertEqual(self.audit, [("asked for the first-look report", "P2")])
        self.wait(api.get_first_look(), "P2")

    def test_only_files_of_the_project_report_are_served(self):
        site = self.reports / "P1"
        (site / "figures").mkdir(parents=True)
        (site / "report.html").write_text("<p>P1</p>")
        (site / "figures" / "a.png").write_bytes(b"png")
        (self.reports / "P2").mkdir()
        (self.reports / "P2" / "secret.txt").write_text("P2 only")
        (site / "escape").symlink_to(self.tmp)
        self.assertEqual(Path(api.api_first_look_view("P1", "").path).name, "report.html")
        self.assertEqual(Path(api.api_first_look_view("P1", "figures/a.png").path).name, "a.png")
        for project, rel in (("P1", "../P2/secret.txt"), ("P1", "escape/tower.env"), ("..", "P2/secret.txt"),
                             ("P1", "missing.html")):
            with self.assertRaises(HTTPException, msg=f"{project}/{rel}"):
                api.api_first_look_view(project, rel)


if __name__ == "__main__":
    unittest.main()
