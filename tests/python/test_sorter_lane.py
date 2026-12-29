"""Spike sorting with a chosen sorter through the Bench: Kilosort, Lupin, or
both for a date picked by hand, one cluster job per well and sorter.

fake_mea_slurm.py runs each job here and a small script plays the computer's
MEA-Analysis Python (sorting needs a graphics card and SpikeInterface). The
Bench side is real: the lane, the job script, copying each well's results, and
what the Spike sorting page is told.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import h5py
import numpy as np
from fastapi import HTTPException

import _path  # noqa: F401
import api
import sort_well
import sorter_lane
from test_slurm import Base
from watcher import JOB_KILOSORT, JOB_LUPIN, JOB_NETWORK

# Plays <MEA-Analysis>/.venv/bin/python: sort_well.py's steps, or a real Python for the rest.
FAKE_PYTHON = """#!{python}
import json, os, sys, pathlib
import numpy as np
a = [x for x in sys.argv[1:] if x != "-u"]
if not a[0].endswith("sort_well.py"):
    os.execv({python!r}, [{python!r}, *a])
spec, recording, out = json.loads(pathlib.Path(a[1]).read_text()), pathlib.Path(a[3]), pathlib.Path(a[4])
sorter, well = spec["sorter"], spec["well"]
with open(os.environ["FAKE_SORT_CALLS"], "a") as fh:
    fh.write(json.dumps([sorter, well, spec["rec"], spec["args"], spec["dup_fix_ms"] or spec["repeat_share"],
                         os.environ.get("CUDA_VISIBLE_DEVICES"), recording.is_file()]) + "\\n")
parts = recording.parts[-6:-1]                      # project, date, chip, assay, run
folder = out.joinpath(*parts) / well
folder.mkdir(parents=True)
if "--clean-up" not in spec["args"]:                # as MEA-Analysis leaves it
    (folder / "binary").mkdir()
    (folder / "binary" / "traces_cached_seg0.raw").write_text("the cleaned recording")
print("MEA-BENCH step 1 of 4 · Cleaning the recording", flush=True)
print("MEA-BENCH step 2 of 4 · Finding neurons with", sorter, flush=True)
host = os.popen("hostname").read().strip()
if os.environ.get("FAKE_SORT_FAIL") == sorter + well and host in os.environ.get("FAKE_SORT_FAIL_ON", host):
    print(os.environ.get("FAKE_SORT_SAYS", "ValueError: broken"))
    sys.exit(int(os.environ.get("FAKE_SORT_RC", "1")))
if os.environ.get("FAKE_SORT_SILENT") == sorter + well:
    (folder / "skipped.json").write_text(json.dumps({{"reason": sorter + " found no neurons in this well"}}))
    sys.exit(10)
print("MEA-BENCH step 4 of 4 · Quality check, bursts and pictures", flush=True)
n = {{"kilosort": 3, "lupin": 4}}[sorter]
t = np.arange(0, 100000, 500)
np.savez(folder / "spikes.npz", sampling_frequency=10000.0, unit_ids=np.arange(n).astype(str),
         samples=np.concatenate([t + 100 * i + (sorter == "lupin") for i in range(n)]),
         units=np.repeat(np.arange(n), len(t)).astype("int32"))
(folder / "raster_burst_plot_60s.png").write_text("picture")
(folder / "summary.json").write_text(json.dumps({{
    "sorter": sorter, "label": sorter.title(), "found": n + 2, "kept": n, "turned_away": {{"Low Amp": 2}},
    "dup_fix_ms": spec["dup_fix_ms"], "repeat_share": spec["repeat_share"]}}))
"""


class SorterBench(Base):
    def setUp(self):
        super().setUp()
        self.lupin_root = self.root / "mea-cluster" / "lupin"
        (self.lupin_root / "venv" / "bin").mkdir(parents=True)
        self.python = self.root / "mea-python" / "bin" / "python3"
        self.python.parent.mkdir(parents=True)
        self.python.write_text(FAKE_PYTHON.format(python=sys.executable))
        self.python.chmod(0o755)
        self.calls = self.root / "sort-calls.jsonl"
        self.sorted_out = self.root / "results-sorting"
        env = mock.patch.dict(os.environ, {"FAKE_SORT_CALLS": str(self.calls), "FAKE_SLURM_NODES": "node-a,node-b",
                                           "FAKE_SLURM_ONE_EACH": "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CUDA_VISIBLE_DEVICES", None)

    def nodes(self):
        return [{**n, "python": str(self.python)} for n in super().nodes()]

    def cfg(self, **kw):
        return super().cfg(**{"sorting_enabled": True, "lupin_root": str(self.lupin_root),
                              "sorting_output_dir": str(self.sorted_out), **kw})

    def project(self, name, dates, wells=("well000", "well001"), assays=("Network", "ActivityScan")):
        p = self.lab / name / name
        for d in dates:
            for i, assay in enumerate(assays):
                r = p / d / "M07037" / assay / f"00000{i + 1}"
                r.mkdir(parents=True)
                with h5py.File(r / "data.raw.h5", "w") as f:
                    for k, w in enumerate(wells):       # as on a 24-well plate: one recording per row of wells
                        f.create_group(f"wells/{w}")
                        f.create_group(f"recordings/rec000{k}/{w}")
                (r / "mxassay.metadata").write_text("[runtime]\nfinished=2026-11-05\n")
        return p

    def st(self, w, d, job=JOB_LUPIN):
        return w.state.get(w.state_key(d.resolve(), job))

    def ended(self, w, d, job=JOB_LUPIN):
        self.assertTrue(self.wait_for(lambda: self.st(w, d, job).get("status") in ("done", "failed"), 60),
                        self.st(w, d, job))
        return self.st(w, d, job)

    def ran(self):
        return [json.loads(x) for x in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def folder(self, sorter, well="well000", date="260901"):
        return self.sorted_out / sorter / "B6J" / date / "M07037" / "Network" / "000001" / well

    W0, W1 = "B6J_260901_M07037_000001_well000", "B6J_260901_M07037_000001_well001"

    def test_both_sorters_side_by_side(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        res = w.queue_folders([str(d)], lane="sorters", user={"name": "Ana", "email": "a@lab.org"})
        self.assertEqual(sorted(q["job"] for q in res["queued"]), [JOB_KILOSORT, JOB_LUPIN])
        for job in (JOB_KILOSORT, JOB_LUPIN):
            e = self.ended(w, d, job)
            self.assertEqual(e["status"], "done", e)
            self.assertEqual({u["step"] for u in e["nf_units"].values()}, {"4 of 4 · Quality check, bursts and pictures"})
        for sorter, kept in (("Kilosort", 3), ("Lupin", 4)):
            for well, unit in (("well000", self.W0), ("well001", self.W1)):
                f = self.folder(sorter, well)
                self.assertTrue(sorter_lane.complete_unit(f, unit))
                self.assertEqual(sorter_lane.well_result(f)["kept"], kept)
                self.assertIn("step 1 of 4", (f / "run.log").read_text())
        ran = self.ran()
        self.assertEqual({(c[0], c[1], c[2]) for c in ran},
                         {(s, f"well00{i}", f"rec000{i}") for s in ("kilosort", "lupin") for i in (0, 1)},
                         "the Network recording only, each well from its own recording")
        self.assertTrue(all(c[6] for c in ran), "the recording is on the computer's own disk")
        self.assertEqual({c[5] for c in ran if c[0] == "lupin"}, {""}, "Lupin never uses the graphics card")
        self.assertEqual({c[5] for c in ran if c[0] == "kilosort"}, {None})
        self.assertFalse(any("--skip-spikesorting" in c[3] or "--output-dir" in c[3] for c in ran))
        self.assertFalse((self.out / "B6J").exists(), "nothing in MEA Orchestration's results")
        self.assertEqual(self.st(w, d, JOB_NETWORK), {}, "the standard analysis is not run")
        self.assertEqual(list(self.shared.iterdir()), [], "shared job folders deleted")
        self.assertEqual(list(self.scratch.iterdir()), [], "scratch deleted")
        self.page(w, d)

    def page(self, w, d):
        """What the Spike sorting page is told about that date."""
        with mock.patch.object(api, "get_watcher", return_value=w):
            (x,) = api.api_sorting()["dates"]
            self.assertEqual((x["date"], x["project"], sorted(x["runs"])), ("260901", "B6J", ["kilosort", "lupin"]))
            self.assertEqual([(u["unit"], u["sorters"]["kilosort"]["result"]["kept"],
                               u["sorters"]["lupin"]["result"]["kept"]) for u in x["wells"]],
                             [(self.W0, 3, 4), (self.W1, 3, 4)])
            r = api.api_sorting_results("B6J", "260901", self.W0)
            self.assertEqual(r["same"], 3, "the same neurons, though each spike is one sample apart")
            self.assertEqual(r["sorters"]["lupin"]["pictures"], {"raster": "raster_burst_plot_60s.png"})
            f = api.api_sorting_file("lupin", "B6J", "260901", self.W0, "raster_burst_plot_60s.png")
            self.assertEqual(Path(f.path), self.folder("Lupin").resolve() / "raster_burst_plot_60s.png")
            for bad, why in (("../well001/summary.json", 403), ("../../../../../../../../x", 404), ("none.png", 404)):
                with self.assertRaises(HTTPException) as e:
                    api.api_sorting_file("lupin", "B6J", "260901", self.W0, bad)
                self.assertEqual(e.exception.status_code, why)
            with self.assertRaises(HTTPException):
                api.api_sorting_results("B6J", "260902", self.W0)

    def test_one_sorter_leaves_the_other_alone(self):
        d = self.project("B6J", ["260901"], wells=("well000",)) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="lupin")
        self.assertEqual(self.ended(w, d)["status"], "done")
        self.assertEqual([c[0] for c in self.ran()], ["lupin"])
        self.assertEqual(self.st(w, d, JOB_KILOSORT), {})
        # Both, later: Lupin's finished well is kept.
        w.queue_folders([str(d)], lane="sorters", rerun=True)
        self.assertEqual(self.ended(w, d, JOB_KILOSORT)["status"], "done")
        self.assertEqual(self.ended(w, d)["status"], "done")
        self.assertEqual([c[0] for c in self.ran()], ["lupin", "kilosort"])

    def test_the_cleaned_recording_stays_behind(self):
        # "Clean up" is off unless Settings says otherwise: MEA-Analysis then keeps it.
        d = self.project("B6J", ["260901"], wells=("well000",)) / "260901"
        for i, clean in enumerate((False, True)):
            w = self.make(sorting_output_dir=str(self.root / f"sorted-{i}"))
            w.cfg.driver_options["clean_up"] = clean
            w.queue_folders([str(d)], lane="sorters", rerun=True)
            for job, name in ((JOB_KILOSORT, "Kilosort"), (JOB_LUPIN, "Lupin")):
                self.assertEqual(self.ended(w, d, job)["status"], "done", (clean, self.st(w, d, job)))
                f = self.root / f"sorted-{i}" / name / self.folder(name).relative_to(self.sorted_out / name)
                self.assertTrue(sorter_lane.complete_unit(f, self.W0))
                self.assertFalse((f / "binary").exists())
            self.assertEqual(list(self.shared.iterdir()), [], "shared job folders deleted")

    def test_a_result_still_being_copied_is_looked_at_again(self):
        f, g = self.root / "a", self.root / "b"
        for x, kept in ((f, 40), (g, 55)):
            x.mkdir()
            (x / "done.json").write_text("{}")
            self.assertIsNone(api._well_result(sorter_lane, x), "summary.json comes last")
            (x / "summary.json").write_text(json.dumps({"found": 100, "kept": kept, "turned_away": {}}))
            self.assertEqual(api._well_result(sorter_lane, x)["kept"], kept)
        # Sorted again: the new done.json is there before the new summary.json.
        os.utime(f / "done.json", (2e9, 2e9))
        self.assertEqual(api._well_result(sorter_lane, f)["kept"], 40)
        (f / "summary.json").write_text(json.dumps({"found": 100, "kept": 41, "turned_away": {}}))
        os.utime(f / "summary.json", (2e9, 2e9))
        self.assertEqual(api._well_result(sorter_lane, f)["kept"], 41)

    def test_a_well_without_neurons_is_an_answer(self):
        os.environ["FAKE_SORT_SILENT"] = "lupinwell001"
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="lupin")
        self.assertEqual(self.ended(w, d)["status"], "done")
        self.assertEqual(sorter_lane.well_result(self.folder("Lupin", "well001")),
                         {"skipped": "lupin found no neurons in this well"})

    def test_a_failed_well_says_why_and_runs_again_alone(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        for sorter, rc, says, why in (
                ("lupin", "1", "ValueError: broken", "finding the neurons failed"),
                ("lupin", "1", "concurrent.futures.process.BrokenProcessPool: A process was terminated", "needs more memory than"),
                ("lupin", "74", "", "the Lupin software was not found"),
                ("kilosort", "1", "torch.OutOfMemoryError: CUDA out of memory.", "graphics card ran out of memory on every computer"),
                ("kilosort", "75", "", "graphics card stayed busy")):
            with mock.patch.dict(os.environ, {"FAKE_SORT_FAIL": sorter + "well001", "FAKE_SORT_RC": rc,
                                              "FAKE_SORT_SAYS": says}):
                w.queue_folders([str(d)], lane=sorter, rerun=True)
                self.assertTrue(self.wait_for(
                    lambda: self.st(w, d, sorter).get("status") == "failed"
                    and why in (self.st(w, d, sorter)["nf_units"][self.W1].get("error") or ""), 60),
                    (why, self.st(w, d, sorter)))
            self.assertEqual(self.st(w, d, sorter)["nf_units"][self.W0]["status"], "done")
        self.calls.write_text("")
        w.queue_folders([str(d)], lane="sorters", rerun=True)
        self.assertTrue(self.wait_for(lambda: all(self.st(w, d, j).get("status") == "done"
                                                  for j in (JOB_KILOSORT, JOB_LUPIN)), 60))
        self.assertEqual(sorted(c[:2] for c in self.ran()), [["kilosort", "well001"], ["lupin", "well001"]])

    def test_a_well_too_big_for_one_graphics_card_goes_to_another_computer(self):
        d = self.project("B6J", ["260901"]) / "260901"
        w = self.make()
        with mock.patch.dict(os.environ, {"FAKE_SORT_FAIL": "kilosortwell001", "FAKE_SORT_FAIL_ON": "node-b",
                                          "FAKE_SORT_SAYS": "torch.OutOfMemoryError: CUDA out of memory."}):
            w.queue_folders([str(d)], lane="kilosort")
            self.assertEqual(self.ended(w, d, JOB_KILOSORT)["status"], "done", self.st(w, d, JOB_KILOSORT))
        u = self.st(w, d, JOB_KILOSORT)["nf_units"][self.W1]
        self.assertEqual((u["too_small"], u["node"], u["error"]), (["node-b"], "node-a", None))
        self.assertEqual(sorted(c[1] for c in self.ran()), ["well000", "well001", "well001"])

    def test_the_double_count_setting_is_kilosorts_and_sorts_again(self):
        d = self.project("B6J", ["260901"], wells=("well000",)) / "260901"
        w = self.make()
        w.queue_folders([str(d)], lane="sorters")
        self.assertEqual((self.ended(w, d)["status"], self.ended(w, d, JOB_KILOSORT)["status"]), ("done", "done"))
        self.assertEqual({(c[0], c[4]) for c in self.ran()}, {("kilosort", None), ("lupin", 0.5)}, "Kilosort's is off by default")
        self.calls.write_text("")
        fixed = self.make(kilosort_dup_fix_ms=0.3)
        self.assertEqual(fixed._settings_snapshot(str(d))["kilosort_dup_fix_ms"], 0.3, "the run's page says so")
        fixed.queue_folders([str(d)], lane="sorters", rerun=True)
        self.assertTrue(self.wait_for(lambda: len(self.ran()) == 1, 60))
        self.assertEqual((self.ended(fixed, d)["status"], self.ended(fixed, d, JOB_KILOSORT)["status"]), ("done", "done"))
        self.assertEqual([(c[0], c[4]) for c in self.ran()], [("kilosort", 0.3)])
        self.assertTrue(self.cfg(lupin_repeat_share=1).sorting_problems())

    def test_switched_off_or_unsafe_it_never_starts(self):
        d = self.project("B6J", ["260901"]) / "260901"
        off = self.make(sorting_enabled=False)
        off.queue_folders([str(d)], lane="lupin")
        self.assertIn("switched off", self.ended(off, d)["error"])
        self.assertEqual(self.ran(), [])
        self.assertFalse({JOB_KILOSORT, JOB_LUPIN} & set(self.cfg().enabled_jobs()), "only a date someone picks")
        self.assertEqual(self.cfg().sorting_problems(), [])
        for bad in (str(self.out), str(self.out / "sorted"), str(self.nas / "sorted"), "sorted", ""):
            self.assertTrue(self.cfg(sorting_output_dir=bad).sorting_problems(), bad)
        none = self.cfg(lupin_root="/nonexistent/lupin")
        self.assertIn("No Lupin software", " ".join(none.sorting_problems()))
        self.assertEqual(none.sorting_problems((JOB_KILOSORT,)), [], "Kilosort does not need Lupin")
        self.assertTrue(self.cfg(executor="local").sorting_problems())

    def test_the_script_is_valid_bash_with_awkward_names(self):
        script = {"token": "t-1", "project": "Proj 'q' $HOME", "date": "260901", "unit": "a b", "well": "well000",
                  "nodes": self.nodes(), "nas_rel": "raw/Proj 'q' $HOME/260901", "rel": "M1/Network/000001/data.raw.h5",
                  "scratch_root": str(self.scratch), "results_root": str(self.shared), "hdf5_plugin_path": "/x"}
        for sorter in sorter_lane.LABEL:
            r = subprocess.run(["bash", "-n"], input=sorter_lane.job_script(sorter=sorter, **script), text=True,
                               capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        for bad in ({"rel": "../x/y/data.raw.h5"}, {"rel": "data.raw.h5"}, {"scratch_root": "/tmp"}, {"project": ".."},
                    {"token": "a/b"}):
            with self.assertRaises(ValueError):
                sorter_lane.job_script(sorter="lupin", **{**script, **bad})


class LupinTest(unittest.TestCase):
    """lupin_sort.py, with Lupin's software (not installed here) played by mocks."""
    def setUp(self):
        self.matching, self.detection = mock.MagicMock(), mock.MagicMock()
        fake = {name: mock.MagicMock() for name in (
            "spikeinterface", "spikeinterface.core", "spikeinterface.sorters", "spikeinterface.sortingcomponents")}
        fake["spikeinterface.sortingcomponents.matching"] = mock.MagicMock(main=self.matching)
        fake["spikeinterface.sortingcomponents.peak_detection"] = mock.MagicMock(matched_filtering=self.detection)
        patch = mock.patch.dict(sys.modules, fake)
        patch.start()
        self.addCleanup(patch.stop)
        sys.modules.pop("lupin_sort", None)
        import lupin_sort
        self.lupin = lupin_sort
        self.addCleanup(sys.modules.pop, "lupin_sort", None)

    def test_the_noise_is_measured_where_there_is_a_signal(self):
        flat = {42: 0.6, 43: 0.2, 44: 0.0}
        seeds = []

        def draw(recording, seed, **k):
            seeds.append(seed)
            pieces = np.ones((1000, 4))
            pieces[:int(1000 * flat.get(seed, 0.3))] = 0
            return pieces

        class Detector:
            def __init__(self, recording):
                self.abs_thresholds = np.array([[0.0, 2.0]])
        self.detection.get_random_data_chunks, self.detection.MatchedFilteringPeakDetector = draw, Detector
        self.lupin.measure_noise_on_signal()
        noise = lambda: self.detection.get_random_data_chunks("recording", num_chunks_per_segment=5)  # noqa: E731
        self.assertEqual((noise().mean(), seeds), (1.0, [42, 43, 44]))
        seeds.clear()
        flat[42] = 0.0
        self.assertEqual((noise().mean(), seeds), (1.0, [42]), "a normal recording: the first draw")
        flat.update({42: 0.6, 44: 0.4})
        self.assertAlmostEqual(noise().mean(), 0.8, msg="flat everywhere: the best of them")
        self.assertEqual(Detector("recording").abs_thresholds.tolist(), [[1e30, 2.0]])

    def test_only_as_many_workers_as_the_memory_holds(self):
        fit = self.lupin.workers_that_fit
        self.assertEqual(fit(27000, 300, 10670, 16), 16, "a MaxTwo well keeps them all")
        self.assertEqual(fit(27000, 1200, 20670, 16), 8)
        self.assertEqual(fit(27000, 2500, 20670, 16), 4)
        self.assertEqual(fit(-5, 9000, 20670, 16), 1)
        with mock.patch.dict(os.environ, {"SLURM_MEM_PER_NODE": "32768"}):
            self.assertTrue(20000 < self.lupin.memory_left() < 32768 - 4096)

    def test_stopped_workers_are_tried_again_with_half(self):
        tried = []

        def run(recording, nodes, job_kwargs, *a, **k):
            tried.append(job_kwargs["n_jobs"])
            if job_kwargs["n_jobs"] > self.enough:
                raise self.lupin.BrokenProcessPool("stopped")
            return "spikes", job_kwargs["chunk_duration"], k
        self.matching.run_node_pipeline = run
        node, recording = mock.MagicMock(), mock.MagicMock()
        node.get_margin.return_value, node.templates.num_samples, node.templates.unit_ids = 300, 70, range(100)
        recording.get_sampling_frequency.return_value = 20000.0
        with mock.patch.object(self.lupin, "memory_left", return_value=27000):
            self.lupin.match_within_memory()
            for self.enough, steps in ((16, [16]), (5, [16, 8, 4]), (0, [16, 8, 4, 2, 1])):
                tried.clear()
                go = lambda: self.matching.run_node_pipeline(  # noqa: E731
                    recording, [node], {"n_jobs": 16, "chunk_duration": "1s"}, names=["spikes"])
                if self.enough:
                    self.assertEqual(go(), ("spikes", "1s", {"names": ["spikes"]}))
                else:
                    self.assertRaises(self.lupin.BrokenProcessPool, go)
                self.assertEqual(tried, steps)


class PartsTest(unittest.TestCase):
    def test_a_second_count_of_a_spike_is_removed(self):
        keep = sort_well.keep_apart(np.array([0, 2, 3, 5, 100, 101]), 3)
        self.assertEqual(keep.tolist(), [True, False, True, False, True, False])

    def test_a_unit_that_repeats_its_neighbour_is_turned_away(self):
        rng = np.random.default_rng(1)
        spikes = lambda n: np.unique(rng.integers(0, 3_000_000, n))      # 5 minutes at 10 kHz
        strong, other = spikes(4000), spikes(900)
        ghost = np.sort(np.concatenate([strong[::10] + 2, spikes(100)]))  # 4 of 5 spikes are the strong one's
        at = [(0, 0), (5, 0), (10, 0), (300, 0)]
        found = sort_well.repeats([ghost, strong, other, strong[::7]], at, 10_000, 0.5)
        self.assertEqual(found, {0: 1}, "not the neuron beside it, nor the same spikes far away")
        self.assertEqual(sort_well.repeats([ghost, strong], at[:2], 10_000, 0.9), {})

    def test_neurons_that_burst_together_are_not_repeats(self):
        rng = np.random.default_rng(2)
        bursts = np.arange(0, 3_000_000, 20_000)
        train = lambda: np.unique((bursts[:, None] + rng.integers(0, 600, (len(bursts), 40))).ravel())
        a, b = train(), train()
        near = (np.searchsorted(b, a + 5, "right") - np.searchsorted(b, a - 5)).mean()
        self.assertGreater(near, 0.5, "many of their spikes are close by chance")
        self.assertEqual(sort_well.repeats([a, b], [(0, 0), (0, 0)], 10_000, 0.5), {})

    def test_every_broken_rule_is_counted(self):
        table = {"reasons": ["Low FR; Low Amp", "Low Amp", "Duplicate of unit 7", "Repeat of unit 3"]}
        self.assertEqual(sort_well.reasons(table), {"Low FR": 1, "Low Amp": 2, "Duplicate": 1, "Repeat": 1})
        self.assertEqual(sort_well.reasons({}), {})
        # A silent well, and one with 2 spikes: nothing to sort. Anything else is a failure.
        self.assertTrue(sort_well.too_few_spikes("ValueError: No spikes detected, cannot continue sorting."))
        self.assertTrue(sort_well.too_few_spikes(
            "in extract_wPCA_wTEMP\n ValueError: n_samples=2 should be >= n_clusters=6."))
        self.assertFalse(sort_well.too_few_spikes("in run\n ValueError: n_samples=2 should be >= n_clusters=6."))
        self.assertFalse(sort_well.too_few_spikes("torch.OutOfMemoryError: CUDA out of memory"))

    def test_missing_numbers_stay_missing(self):
        self.assertEqual([sort_well.number(x) for x in (1.234567, None, float("nan"), "x")], [1.23457, None, None, None])


if __name__ == "__main__":
    unittest.main()
