"""Saving settings while someone else's dates run.

One person's dates are in line or running; another saves different settings.
The dates already added keep the settings they were added with, and only the
dates added afterwards use the new ones. Stand-in jobs, temporary folders.
"""
import copy
import time
import unittest

import _path  # noqa: F401
import test_watch_list as watch_list
from watcher import JOB_ACTIVITY

ANA = watch_list.ANA


class SettingsWhileRunningTest(watch_list.Lab):
    make = watch_list.WatchTest.make
    wait_for = watch_list.WatchTest.wait_for

    def watch(self, **kw):
        w = self.make(**kw)
        # What each job sees as its settings, read on the job's own thread.
        self.seen = {}
        take = w._take_slot

        def spy(job, key, slot, timeout=None):
            self.seen.setdefault(key.split("::")[0].rsplit("/", 1)[-1], w.cfg.output_dir)
            return take(job, key, slot) if timeout is None else take(job, key, slot, timeout=timeout)
        w._take_slot = spy
        return w

    def new_settings(self, w, **change):
        cfg = copy.deepcopy(w.cfg)
        for k, v in change.items():
            if k == "output_dir":
                cfg.driver_options["output_dir"] = v
            else:
                setattr(cfg, k, v)
        return cfg

    def test_dates_already_added_keep_their_settings(self):
        a = self.project("A", ["260901", "260902", "260903"])
        out_a, out_b = str(self.root / "results_a"), str(self.root / "results_b")
        w = self.watch(max_concurrent_activity=1, driver_options={"output_dir": out_a})
        w.cfg.add_watch(str(a), ANA)
        d1, d2, d3 = sorted(a.iterdir())
        self.seconds.update({"260901": 1.5, "260902": 0.2, "260903": 0.2})
        w.dispatch(d1, JOB_ACTIVITY)
        w.dispatch(d2, JOB_ACTIVITY)
        k = lambda d: w.state_key(d.resolve(), JOB_ACTIVITY)
        self.assertTrue(self.wait_for(lambda: w.state.status(k(d1)) == "running"))
        self.assertIn(w.state.status(k(d2)), ("dispatched", "queued"), "waiting behind it")

        w.apply_config(self.new_settings(w, output_dir=out_b))
        w.dispatch(d3, JOB_ACTIVITY)
        self.assertTrue(self.wait_for(
            lambda: all(w.state.status(k(d)) == "done" for d in (d1, d2, d3)), 30))

        self.assertEqual(self.seen, {"260901": out_a, "260902": out_a, "260903": out_b})
        self.assertEqual(w.state.get(k(d2))["output_dir"].startswith(out_a), True,
                         "the waiting date's results still go where they were going")
        self.assertEqual(w.cfg.output_dir, out_b, "the saved settings are the ones in force now")
        self.assertEqual([str(p) for p in w.cfg.watched()], [str(a)], "the watched projects are kept")

    def test_how_many_at_once_applies_when_nothing_runs(self):
        a = self.project("A", ["260901", "260902"])
        w = self.watch(max_concurrent_activity=1)
        w.cfg.add_watch(str(a), ANA)
        w.apply_config(self.new_settings(w, max_concurrent_activity=2))
        d1, d2 = sorted(a.iterdir())
        self.seconds.update({"260901": 1.5, "260902": 1.5})
        w.dispatch(d1, JOB_ACTIVITY)
        w.dispatch(d2, JOB_ACTIVITY)
        k = lambda d: w.state_key(d.resolve(), JOB_ACTIVITY)
        self.assertTrue(self.wait_for(
            lambda: w.state.status(k(d1)) == "running" and w.state.status(k(d2)) == "running", 5),
            "two at once after the change")
        self.assertTrue(self.wait_for(lambda: w.state.status(k(d2)) == "done", 30))

    def test_main_thread_sees_the_live_settings(self):
        w = self.watch()
        own = self.new_settings(w, output_dir="/elsewhere")
        self.assertEqual(w.with_cfg(own, lambda: w.cfg.output_dir), "/elsewhere")
        self.assertNotEqual(w.cfg.output_dir, "/elsewhere", "only for that call, on that thread")


if __name__ == "__main__":
    unittest.main()
