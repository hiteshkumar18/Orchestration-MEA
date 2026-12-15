"""Old projects from the master sheet, analysed when the bench is free.

The lab's master sheet lists every recorded project and its folder, written on
another computer (/sessions/<name>/mnt/raw_data/...). The bench reads it,
works out every date, and analyses the ones not done yet, oldest first, when
no one else needs the Network slots. A person's date always goes first: an
old date holding the slot is stopped for it ("preempted") and carries on
later, keeping the wells it finished.
"""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import openpyxl

import _path  # noqa: F401
import backfill
from backfill import Feeder, MasterDB, find_dates, needs, read_sheet, trim_path
from watcher import JOB_ACTIVITY, JOB_NETWORK, JobConfig, Watcher

SLEEP = "import time, sys; time.sleep(float(sys.argv[1]))"
ANA = {"name": "Ana", "email": "ana@lab.edu"}
HEADER = ["Project Name", "Source", "Found", "Filepath", "Drive/Computer", "Lab"]
SESSION = "/sessions/modest-optimistic-faraday/mnt/raw_data/"


def recording(date: Path, chip="M07037", run="000001", assay="Network"):
    r = date / chip / assay / run
    r.mkdir(parents=True, exist_ok=True)
    (r / "data.raw.h5").write_bytes(b"x" * 64)
    return r / "data.raw.h5"


class Lab(unittest.TestCase):
    """raw_data/ with the sheet and the MaxTwo computer's drives, like the NAS."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.raw = self.root / "raw_data"
        self.drive = self.raw / "rbs_maxtwo_desktop" / "harddisk20tb"
        self.out = self.root / "results"
        self.out.mkdir()
        self.rows = []

    def project(self, name, dates, drive=None, nested=True):
        """<drive>/<name>/<name>/<date>/... with a Network and an ActivityScan recording."""
        top = (drive or self.drive) / name
        inner = top / name if nested else top
        for d in dates:
            recording(inner / d)
            recording(inner / d, assay="ActivityScan")
        return top

    def row(self, name, folder: Path, drive="rbs_maxtwo_desktop/harddisk20tb"):
        rel = folder.relative_to(self.raw)
        self.rows.append([name, "Original Sheet", "Yes", SESSION + str(rel), drive, "RBS"])

    def sheet(self, extra=()):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Verified Master Sheet"
        ws.append(HEADER)
        for r in self.rows + list(extra):
            ws.append(r)
        legend = wb.create_sheet("Legend")
        legend.append(["Legend", None])
        legend.append(["White rows", "Project from the original master sheet"])
        path = self.raw / "MaxTwo_Project_Master_Sheet_VERIFIED.xlsx"
        self.raw.mkdir(parents=True, exist_ok=True)
        wb.save(path)
        return path


class SheetTest(Lab):
    def test_paths_are_trimmed_to_this_computer(self):
        self.assertEqual(trim_path(SESSION + "rbs_maxtwo_desktop/harddisk20tb/P", self.raw),
                         self.raw / "rbs_maxtwo_desktop/harddisk20tb/P")
        self.assertIsNone(trim_path("C:\\Users\\mxwbio\\P", self.raw))

    def test_rows_and_dates(self):
        a = self.project("CDKL5_T2", ["250115", "250121"])
        lab = self.drive / "Fink Lab"
        self.project("Fink_1", ["240601"], drive=lab)              # a lab folder of projects
        day = self.drive / "240301"
        recording(day)                                             # a row that is a date
        copy = self.project("CDKL5_T2", ["250115"], drive=self.raw / "rbs_maxtwo_desktop" / "ssd4tb")
        for name, f in (("CDKL5_T2", a), ("Fink Lab", lab), ("240301", day)):
            self.row(name, f)
        self.row("CDKL5_T2", copy, drive="rbs_maxtwo_desktop/ssd4tb")
        maxone = self.raw / "irc_maxone_desktop" / "home" / "P1"
        maxone.mkdir(parents=True)
        self.row("P1", maxone, drive="irc_maxone_desktop/home/mxwbio")
        sheet = self.sheet(extra=[["Odd", "", "", "D:\\data\\Odd", "rbs_maxtwo_desktop", ""],
                                  ["Gone", "", "", SESSION + "rbs_maxtwo_desktop/harddisk20tb/Gone",
                                   "rbs_maxtwo_desktop/harddisk20tb", ""]])

        rows = read_sheet(sheet)
        self.assertEqual(len(rows), 7, "the legend sheet is ignored")
        self.assertEqual(rows[0]["folder"], str(a))
        self.assertEqual(sorted(p.name for p in find_dates(lab)), ["240601"])
        self.assertEqual(find_dates(day), [day])

        db = MasterDB(self.root / "work" / "master.sqlite")
        f = Feeder(lambda: None, db)
        f.read_sheet_now(sheet)
        listed = db.list()
        self.assertEqual(sorted(Path(d["path"]).relative_to(self.raw).as_posix()
                                for d in listed["dates"]),
                         ["rbs_maxtwo_desktop/harddisk20tb/240301",
                          "rbs_maxtwo_desktop/harddisk20tb/CDKL5_T2/CDKL5_T2/250115",
                          "rbs_maxtwo_desktop/harddisk20tb/CDKL5_T2/CDKL5_T2/250121",
                          "rbs_maxtwo_desktop/harddisk20tb/Fink Lab/Fink_1/Fink_1/240601",
                          "rbs_maxtwo_desktop/ssd4tb/CDKL5_T2/CDKL5_T2/250115"],
                         "MaxOne rows are left out")
        notes = {r["name"]: r["note"] for r in db.sheet_rows() if r["note"]}
        self.assertEqual(notes, {"Odd": "the path does not go through raw_data",
                                 "Gone": "folder not found"})
        self.assertEqual(db.meta("maxtwo_rows"), "6")
        # Oldest first.
        self.assertEqual([d["date"] for d in db.next_up()],
                         ["240301", "240601", "250115", "250115", "250121"])

    def test_a_projects_dates_by_its_name_on_the_sheet(self):
        # Each project's row on the Master Sheet tab lists its finished dates, each
        # with its report: by the sheet's exact name, not every name containing it.
        a = self.project("CDKL5_T2", ["250115", "250121"])
        b = self.project("CDKL5_T2_B", ["250201"])
        self.row("CDKL5_T2", a)
        self.row("CDKL5_T2_B", b)
        db = MasterDB(self.root / "work" / "master.sqlite")
        Feeder(lambda: None, db).read_sheet_now(self.sheet())
        self.assertEqual(len(db.list(q="CDKL5_T2")["dates"]), 3)
        mine = db.list(sheet="CDKL5_T2")
        self.assertEqual((mine["total"], [d["date"] for d in mine["dates"]]), (2, ["250115", "250121"]))
        db.set_state(str(a / "CDKL5_T2" / "250121"), "done", "analysed from the master sheet")
        done = db.list(state="done", sheet="CDKL5_T2")["dates"]
        self.assertEqual([d["date"] for d in done], ["250121"])
        self.assertEqual(db.list(sheet="CDKL5")["total"], 0)

    def test_recording_numbers_are_not_dates(self):
        self.assertTrue(backfill.is_date("240101"))
        for name in ("000014", "241301", "240100", "991231", "24010"):
            self.assertFalse(backfill.is_date(name), name)
        old = self.drive / "Ammara_backup"
        (old / "000014" / "analysis").mkdir(parents=True)        # recordings with no date above
        (old / "M06792" / "Activity" / "000001").mkdir(parents=True)
        self.assertEqual(find_dates(old), [])

    def test_reading_again_keeps_what_is_known(self):
        a = self.project("P", ["250101", "250102"])
        self.row("P", a)
        sheet = self.sheet()
        db = MasterDB(self.root / "master.sqlite")
        f = Feeder(lambda: None, db)
        f.read_sheet_now(sheet)
        first = db.next_up()[0]["path"]
        db.set_state(first, "done", "analysed")
        self.rows = []
        sheet = self.sheet()                       # the project left the sheet
        f.read_sheet_now(sheet)
        self.assertEqual(db.counts(), {}, "dates no longer listed are not shown")
        self.row("P", a)
        f.read_sheet_now(self.sheet())
        self.assertEqual(db.counts(), {"done": 1, "waiting": 1})


class OrderTest(Lab):
    def test_projects_done_first_and_left_out(self):
        for name, dates in (("Old", ["230101"]), ("SPTAN1_2", ["230906", "230907"]),
                            ("CDKL5_Organoids_T1", ["231113"]), ("Test_Paula", ["230914"])):
            self.row(name, self.project(name, dates))
        db = MasterDB(self.root / "master.sqlite")
        Feeder(lambda: None, db).read_sheet_now(self.sheet())
        order = lambda first=(): [(d["project"], d["date"]) for d in db.next_up(first=first)]
        self.assertEqual(order()[0], ("Old", "230101"), "oldest first")
        self.assertEqual(order(("SPTAN1_2", "CDKL5_Organoids_T1")),
                         [("SPTAN1_2", "230906"), ("SPTAN1_2", "230907"), ("CDKL5_Organoids_T1", "231113"),
                          ("Old", "230101"), ("Test_Paula", "230914")],
                         "the projects done first, oldest first among them, then the rest")
        db.apply_skip(("Test_Paula",))
        self.assertNotIn(("Test_Paula", "230914"), order())
        self.assertEqual(db.counts().get("left_out"), 1)
        db.apply_skip(())
        self.assertIn(("Test_Paula", "230914"), order(), "back in line when put back")
        names = {p["name"]: p for p in db.projects()}
        self.assertEqual(names["SPTAN1_2"]["dates"], 2)


class Bench(Lab):
    """A real Watcher with stand-in jobs, and the feeder driving it."""

    def make(self, seconds=None, **kw):
        kw.setdefault("work_dir", str(self.root / "work"))
        kw.setdefault("run_network", True)
        kw.setdefault("run_activity", True)
        kw.setdefault("max_concurrent_network", 1)
        kw.setdefault("gpu_cooldown_seconds", 0)
        kw.setdefault("queue_poll_seconds", 1)
        kw.setdefault("kill_grace_seconds", 2)
        kw.setdefault("backfill_enabled", True)
        kw.setdefault("backfill_min_free_gb", 0)
        kw.setdefault("driver_options", {"output_dir": str(self.out), "skip_spikesorting": True})
        w = Watcher(JobConfig(**kw), reconcile=False)
        w.preflight = lambda: {"ok": True}
        self.seconds = seconds if seconds is not None else {}
        w.build_command = lambda run_dir, job: [
            sys.executable, "-c", SLEEP,
            str(self.seconds.get((run_dir.name, job), self.seconds.get(run_dir.name, 0.3)))]
        def stop():
            w.hold()
            self.wait_for(lambda: not any(e.get("status") in ("dispatched", "queued", "running")
                                          for e in w.state.all().values()), 20)
        self.addCleanup(stop)
        self.w = w
        self.feeder = Feeder(lambda: w, MasterDB(self.root / "work" / "master.sqlite"))
        return w

    def read(self):
        self.w.cfg.backfill_sheet = str(self.sheet())
        self.feeder.read_sheet_now(Path(self.w.cfg.backfill_sheet))

    def wait_for(self, cond, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.1)
        return False

    def state(self, date: Path, job=JOB_NETWORK):
        return self.w.state.get(self.w.state_key(date.resolve(), job))

    def db_state(self, date: Path):
        return self.feeder.db.get(str(date))["state"]


class DoneCheckTest(Bench):
    def test_results_in_the_results_folder_count_as_done(self):
        p = self.project("P", ["250101"])
        date = p / "P" / "250101"
        w = self.make()
        self.assertEqual(needs(w, date), {JOB_NETWORK: "todo", JOB_ACTIVITY: "todo"})
        wells = self.out / "P" / "250101" / "M07037" / "Network" / "000001"
        for well in ("well000", "well001"):
            (wells / well).mkdir(parents=True)
            (wells / well / "network_results.json").write_text("{}")
        act = self.out / "P" / "ActivityScan" / "250101" / "M07037" / "000001"
        act.mkdir(parents=True)
        (act / "summary.json").write_text("{}")
        self.assertEqual(needs(w, date), {JOB_NETWORK: "done", JOB_ACTIVITY: "done"})
        (wells / "well002").mkdir()                # a well that did not finish
        self.assertEqual(needs(w, date)[JOB_NETWORK], "todo")

    def test_done_and_empty_dates_are_not_started(self):
        p = self.project("P", ["250101"])
        empty = self.drive / "Q" / "Q" / "250102"
        empty.mkdir(parents=True)                  # a date with no recordings
        self.row("P", p)
        self.row("Q", self.drive / "Q")
        w = self.make()
        self.read()
        self.w.dispatch = lambda *a, **k: self.fail("nothing should start")
        import backfill as bf
        real = bf.needs
        bf.needs = lambda w, d: {JOB_NETWORK: "done", JOB_ACTIVITY: "none"} if d.name == "250101" \
            else real(w, d)
        self.addCleanup(setattr, bf, "needs", real)
        self.feeder.tick()
        self.assertEqual(self.db_state(p / "P" / "250101"), "done")
        self.assertEqual(self.db_state(empty), "nothing")


class FeedTest(Bench):
    def test_oldest_date_first_with_both_analyses_and_its_own_settings(self):
        new = self.project("New", ["260101"])
        old = self.project("Old", ["240101"])
        self.row("New", new)
        self.row("Old", old)
        w = self.make(seconds={"240101": 1, "260101": 0.2})
        self.read()
        self.feeder.tick()
        d = old / "Old" / "240101"
        e = self.state(d)
        self.assertTrue(e["backfill"])
        self.assertEqual(e["started_by"], "Master sheet")
        self.assertTrue(self.state(d, JOB_ACTIVITY)["backfill"], "the activity scan as well")
        self.assertEqual(self.db_state(d), "running")
        self.feeder.tick()
        self.assertIsNone(self.state(new / "New" / "260101").get("status"),
                          "one date at a time while the slot is taken")
        self.assertTrue(self.wait_for(lambda: self.state(d).get("status") == "done"
                                      and self.state(d, JOB_ACTIVITY).get("status") == "done"))
        self.feeder.tick()
        self.assertEqual(self.db_state(d), "done")
        self.assertEqual(self.state(new / "New" / "260101")["status"] in
                         ("dispatched", "queued", "running", "done"), True)
        self.assertNotIn(self.w.state_key(d.resolve(), JOB_NETWORK),
                         [r["path"] for r in w.snapshot()["runs"]],
                         "finished old dates are not listed on Progress")

    def test_a_running_date_says_which_computer_it_is_on(self):
        old = self.project("Old", ["240101"])
        self.row("Old", old)
        w = self.make(seconds={"240101": 5})
        self.read()
        self.feeder.tick()
        d = old / "Old" / "240101"
        key = w.state_key(d.resolve(), JOB_NETWORK)
        self.assertTrue(self.wait_for(lambda: self.state(d).get("status") == "running"))
        w.state.update(key, worker="benshalom-labtower2")      # as the cluster says
        running = {r["job"]: r for r in self.feeder.summary(w)["running"]}
        self.assertEqual(running[JOB_NETWORK]["worker"], "benshalom-labtower2")
        self.assertIsNone(running[JOB_ACTIVITY]["worker"], "an Activity scan runs where the bench runs")

    def test_settings_are_forced(self):
        p = self.project("P", ["250101"])
        w = Watcher(JobConfig(work_dir=str(self.root / "w2"), dry_run=True, driver_options={
            "output_dir": str(self.out), "skip_spikesorting": False, "clean_up": False}),
            reconcile=False)
        d = p / "P" / "250101"
        w.dispatch(d, JOB_NETWORK, user=backfill.MASTER_USER, backfill=True)
        cmd = w.state.get(w.state_key(d.resolve(), JOB_NETWORK))["command"]
        self.assertIn("--skip-spikesorting", cmd)
        self.assertIn("--clean-up", cmd)
        self.assertFalse(w.cfg.driver_options["skip_spikesorting"], "saved settings untouched")

    def test_nothing_starts_while_a_person_waits_or_when_blocked(self):
        p = self.project("P", ["250101"])
        u = self.project("U", ["261201"])
        self.row("P", p)
        w = self.make(seconds={"261201": 2})
        self.read()
        w.dispatch(u / "U" / "261201", JOB_NETWORK, user=ANA)
        w.dispatch(u / "U" / "261201", JOB_ACTIVITY, user=ANA)
        self.assertTrue(self.wait_for(lambda: self.state(u / "U" / "261201").get("status") == "running"))
        self.feeder.tick()
        self.assertEqual(self.db_state(p / "P" / "250101"), "waiting", "the slot is taken")
        self.assertTrue(self.wait_for(lambda: self.state(u / "U" / "261201").get("status") == "done"))
        for change, why in ((dict(backfill_enabled=False), "off"),
                            (dict(backfill_min_free_gb=1e12), "the results disk has"),
                            (dict(dry_run=True), "test mode")):
            old = {k: getattr(w.cfg, k) for k in change}
            for k, v in change.items():
                setattr(w.cfg, k, v)
            self.feeder.tick()
            self.assertIn(why, self.feeder.status)
            self.assertEqual(self.db_state(p / "P" / "250101"), "waiting")
            for k, v in old.items():
                setattr(w.cfg, k, v)
        self.feeder.pause("Ana")
        self.feeder.tick()
        self.assertIn("paused by Ana", self.feeder.status)
        self.feeder.carry_on()
        self.feeder.tick()
        self.assertEqual(self.db_state(p / "P" / "250101"), "running")

    def test_a_project_done_first_starts_before_older_dates(self):
        old = self.project("Old", ["230101"])
        first = self.project("SPTAN1_2", ["230906"])
        skip = self.project("Test_Paula", ["220101"])
        for name, f in (("Old", old), ("SPTAN1_2", first), ("Test_Paula", skip)):
            self.row(name, f)
        w = self.make(seconds={"230906": 1})
        w.cfg.backfill_first = ["SPTAN1_2"]
        w.cfg.backfill_skip = ["Test_Paula"]
        self.read()
        self.feeder.tick()
        self.assertEqual(self.db_state(first / "SPTAN1_2" / "230906"), "running")
        self.assertEqual(self.db_state(old / "Old" / "230101"), "waiting")
        self.assertEqual(self.db_state(skip / "Test_Paula" / "220101"), "left_out",
                         "left out, though it is the oldest")

    def test_three_failures_in_a_row_pause_the_master_sheet(self):
        dates = ["240101", "240102", "240103", "240104"]
        p = self.project("P", dates)
        self.row("P", p)
        w = self.make()
        self.read()
        db = self.feeder.db
        for d in dates[:2]:
            db.set_state(str(p / "P" / d), "failed", "all wells failed")
            time.sleep(0.01)
        self.assertFalse(self.feeder.check_failures(), "two are not enough")
        db.set_state(str(p / "P" / dates[2]), "failed", "all wells failed")
        self.feeder.tick()
        self.assertIn("3 dates in a row failed", self.feeder.status)
        self.assertEqual(self.db_state(p / "P" / dates[3]), "waiting", "nothing new starts")
        self.feeder.carry_on()
        self.assertFalse(self.feeder.check_failures(), "earlier failures do not count again")
        self.feeder.tick()
        self.assertEqual(self.db_state(p / "P" / dates[3]), "running")

    def test_watched_projects_are_left_to_the_people_watching(self):
        p = self.project("P", ["250101"])
        self.row("P", p)
        w = self.make()
        w.cfg.add_watch(str(p / "P"), ANA)
        self.read()
        self.feeder.tick()
        self.assertEqual(self.db_state(p / "P" / "250101"), "skipped")


class RetryTest(Bench):
    def test_failed_dates_put_back_in_line_are_checked_again(self):
        dates = ["240101", "240102", "240103"]
        p = self.project("P", dates)
        self.row("P", p)
        w = self.make()
        ds = [p / "P" / d for d in dates]
        works = w.build_command
        w.build_command = lambda run_dir, job: [sys.executable, "-c", "raise SystemExit(1)"]
        self.read()

        def all_failed():
            self.feeder.tick()
            return "3 dates in a row failed" in self.feeder.status
        self.assertTrue(self.wait_for(all_failed, 60), [self.db_state(d) for d in ds])

        # The cause is fixed: two dates turn out to have their results after
        # all (as when only the copy back failed), the third must run again.
        w.build_command = works
        for d in ds[:2]:
            wells = self.out / "P" / d.name / "M07037" / "Network" / "000001" / "well000"
            wells.mkdir(parents=True)
            (wells / "network_results.json").write_text("{}")
            act = self.out / "P" / "ActivityScan" / d.name / "M07037" / "000001"
            act.mkdir(parents=True)
            (act / "summary.json").write_text("{}")
        self.assertEqual(self.feeder.db.retry([str(d) for d in ds]), 3)
        self.feeder.carry_on()
        self.feeder.tick()
        self.assertEqual(self.feeder.status, "ready", "their old failures do not count again")
        self.assertEqual([self.db_state(d) for d in ds], ["done", "done", "running"])
        self.feeder.tick()
        self.assertEqual([self.db_state(d) for d in ds[:2]], ["done", "done"], "and stay done")
        self.assertTrue(self.wait_for(lambda: self.state(ds[2]).get("status") == "done"))
        self.assertTrue(self.wait_for(
            lambda: (self.feeder.tick(), self.db_state(ds[2]) == "done")[1], 30))
        self.assertEqual(self.feeder.status, "ready")


    def test_a_run_that_ends_before_its_date_is_marked_running_is_followed(self):
        p = self.project("P", ["240101"])
        self.row("P", p)
        w = self.make()
        d = p / "P" / "240101"

        def fails_at_once(run_dir, job, **kw):
            # As a cluster date that is not on the NAS: failed before
            # dispatch returns, so before the date is marked running.
            w.state.update(w.state_key(run_dir.resolve(), job), status="failed", backfill=True,
                           completed_at=backfill._now(), error="this date is not on the NAS")
        w.dispatch = fails_at_once
        self.read()
        self.feeder.tick()
        self.assertEqual(self.db_state(d), "running")
        self.feeder.tick()
        self.assertEqual(self.db_state(d), "failed", "not left running for ever")


class PreemptTest(Bench):
    def test_a_persons_date_stops_an_old_one_which_carries_on_first(self):
        a = self.project("A", ["240101"])
        b = self.project("B", ["240202"])
        u = self.project("U", ["261201"])
        self.row("A", a)
        self.row("B", b)
        w = self.make(seconds={("240101", JOB_NETWORK): 30})
        # Keep the person's job in its slot until we have checked the queue.
        release = self.root / "release"
        command = w.build_command
        wait = ("import sys, time, pathlib\n"
                "end = time.monotonic() + 60\n"
                "while not pathlib.Path(sys.argv[1]).exists() and time.monotonic() < end: time.sleep(.1)")
        w.build_command = lambda d, job: ([sys.executable, "-c", wait, str(release)]
                                          if d.name == "261201" else command(d, job))
        self.read()
        da, db_, du = a / "A" / "240101", b / "B" / "240202", u / "U" / "261201"
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "running"))

        w.dispatch(du, JOB_NETWORK, user=ANA)          # a person's date arrives
        self.assertEqual(w.line_now(JOB_NETWORK), [w.state_key(du.resolve(), JOB_NETWORK)])
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "preempted"))
        self.assertIn("paused to make room", self.state(da)["detail"])
        self.assertTrue(self.wait_for(lambda: self.state(du).get("status") == "running"))
        self.feeder.tick()
        self.assertEqual(self.db_state(da), "paused")
        self.assertEqual(self.db_state(db_), "waiting", "nothing new starts while the person runs")
        release.touch()
        self.assertTrue(self.wait_for(lambda: self.state(du).get("status") == "done"))
        self.seconds[("240101", JOB_NETWORK)] = 0.3
        self.feeder.tick()
        self.assertEqual(self.state(da)["status"] in ("dispatched", "queued", "running"), True,
                         "the paused date goes first")
        self.assertIn("carrying on", self.state(da)["detail"] or "carrying on")
        self.assertIsNone(self.state(db_).get("status"))
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "done"))
        self.feeder.tick()
        self.assertEqual(self.db_state(da), "done")
        runs = w.history.list(project="A")["runs"] if hasattr(w.history, "list") else []
        if runs:
            self.assertEqual(sorted(r["status"] for r in runs if r["job"] == JOB_NETWORK),
                             ["done", "preempted"])

    def test_a_persons_date_goes_ahead_of_old_dates_in_line(self):
        a = self.project("A", ["240101"])
        self.row("A", a)
        w = self.make(seconds={"261201": 3, "240101": 0.2})
        u = self.project("U", ["261201", "261202"])
        w.dispatch(u / "U" / "261201", JOB_NETWORK, user=ANA)
        self.assertTrue(self.wait_for(lambda: self.state(u / "U" / "261201").get("status") == "running"))
        w.dispatch(a / "A" / "240101", JOB_NETWORK, user=backfill.MASTER_USER, backfill=True)
        w.dispatch(u / "U" / "261202", JOB_NETWORK, user=ANA)
        self.assertEqual([Path(k.split("::")[0]).name for k in w.line_now(JOB_NETWORK)],
                         ["261202", "240101"])

    def test_stop_all_pauses_old_projects_and_they_carry_on_later(self):
        a = self.project("A", ["240101"])
        self.row("A", a)
        w = self.make(seconds={("240101", JOB_NETWORK): 30})
        self.read()
        da = a / "A" / "240101"
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "running"))
        self.feeder.pause("Ana")
        w.cancel_all()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "failed"))
        self.feeder.tick()
        self.assertEqual(self.db_state(da), "paused")
        self.feeder.carry_on()
        self.seconds[("240101", JOB_NETWORK)] = 0.2
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "done"))

    def test_a_date_someone_analysed_themselves_is_not_analysed_again(self):
        a = self.project("A", ["240101"])
        self.row("A", a)
        w = self.make(seconds={"240101": 0.5})
        self.read()
        da = a / "A" / "240101"
        for job in (JOB_NETWORK, JOB_ACTIVITY):
            w.dispatch(da, job, user=ANA)
        self.assertTrue(self.wait_for(lambda: all(self.state(da, j).get("status") == "done"
                                                  for j in (JOB_NETWORK, JOB_ACTIVITY))))
        # What their run left in the results folder (the stand-in job writes nothing).
        well = self.out / "A" / "240101" / "M07037" / "Network" / "000001" / "well000"
        well.mkdir(parents=True)
        (well / "network_results.json").write_text("{}")
        act = self.out / "A" / "ActivityScan" / "240101" / "M07037" / "000001"
        act.mkdir(parents=True)
        (act / "summary.json").write_text("{}")
        self.feeder.tick()
        self.assertEqual(self.db_state(da), "done")
        self.assertFalse(self.state(da).get("backfill"), "not started again as an old date")

    def test_with_two_slots_only_one_old_date_stops_for_one_person(self):
        a = self.project("A", ["240101"])
        b = self.project("B", ["240202"])
        u = self.project("U", ["261201"])
        self.row("A", a)
        self.row("B", b)
        w = self.make(max_concurrent_network=2,
                      seconds={("240101", JOB_NETWORK): 30, ("240202", JOB_NETWORK): 30, "261201": 0.5})
        self.read()
        da, db_ = a / "A" / "240101", b / "B" / "240202"
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(da).get("status") == "running"))
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(db_).get("status") == "running"))
        w.dispatch(u / "U" / "261201", JOB_NETWORK, user=ANA)
        self.feeder.tick()
        self.assertTrue(self.wait_for(lambda: self.state(db_).get("status") == "preempted"),
                        "the one started last stops")
        self.feeder.tick()
        self.assertEqual(self.state(da)["status"], "running", "the other carries on")
        self.assertTrue(self.wait_for(
            lambda: self.state(u / "U" / "261201").get("status") == "done"))
    def test_no_old_date_starts_while_a_persons_date_is_not_running_yet(self):
        # On the cluster a person's date leaves the line before it is sent:
        # earlier results are copied for it first. An old date started then
        # reached the cluster's queue first and took the computer.
        p = self.project("P", ["250101"])
        self.row("P", p)
        w = self.make()
        self.read()
        person = str(self.root / "U" / "U" / "261201") + "::" + JOB_NETWORK
        for status in ("dispatched", "queued"):
            w.state.update(person, status=status, job=JOB_NETWORK)
            self.assertIsNone(self.feeder.feed(w), status)
            self.assertEqual(self.db_state(p / "P" / "250101"), "waiting")
        w.state.update(person, status="running")
        self.assertIsNotNone(self.feeder.feed(w), "once it runs, the free slot is used")

    def test_every_slot_the_bench_has_is_used(self):
        # On the cluster the bench hands Slurm three dates at once (one per
        # computer), whatever the local limit says.
        dates = [self.project(n, [d]) for n, d in (("A", "240101"), ("B", "240202"), ("C", "240303"))]
        for name, p in zip("ABC", dates):
            self.row(name, p)
        w = self.make(max_concurrent_network=1, run_activity=False,
                      seconds={"240101": 30, "240202": 30, "240303": 30})
        w._slots[JOB_NETWORK] = threading.Semaphore(3)
        w._slots[JOB_NETWORK].size = 3
        self.read()
        ds = [p / n / d for p, n, d in zip(dates, "ABC", ("240101", "240202", "240303"))]
        for date in ds:
            self.feeder.tick()
            self.assertTrue(self.wait_for(lambda: self.state(date).get("status") == "running"))
        self.assertTrue(self.wait_for(lambda: all(self.state(d).get("status") == "running" for d in ds)),
                        [self.state(d).get("status") for d in ds])


if __name__ == "__main__":
    unittest.main()
