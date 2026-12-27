"""A scan that would give wrong numbers is refused, not measured: a block with a
part missing, amplitudes with no scale, another assay's recordings."""
import json
import tempfile
import unittest
from pathlib import Path

import h5py
import numpy as np

import _path  # noqa: F401
import activity_scan
import maxwell_summary
from test_maxwell_summary import scan_blocks, write_recording


class ScanChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "in" / "260923"
        self.out = Path(self.tmp.name) / "out"

    def recording(self, chip="M1", assay="ActivityScan", run="000001", drop=(), change=None):
        """One stand-in recording. drop: paths to delete; change: {path: value}."""
        path = self.root / chip / assay / run / "data.raw.h5"
        write_recording(path, scan_blocks(), chip=chip)
        with h5py.File(path, "a") as f:
            for name in [*drop, *(change or {})]:
                del f[name]
            for name, value in (change or {}).items():
                f[name] = value
        return path

    def main(self, *extra):
        activity_scan.main([str(self.root), "--output-dir", str(self.out), "--no-figures", *extra])

    def index(self):
        return json.loads((self.out / "activity_scan_index.json").read_text())

    # -- a block with a part missing ---------------------------------------- #
    def test_a_complete_scan_is_measured_as_before(self):
        wells = activity_scan.extract_file(self.recording())
        self.assertEqual({w: int(a.spikes.sum()) for w, a in wells.items()}, {0: 21, 1: 10})
        self.assertEqual(wells[0].blocks, 2)

    def test_a_missing_part_is_refused_and_named(self):
        for part in ("spikes", "settings/mapping", "well_id"):
            with self.subTest(part=part):
                path = self.recording(drop=[f"data_store/data0001/{part}"])
                with self.assertRaisesRegex(ValueError, f"data0001 has no {part}"):
                    activity_scan.extract_file(path)

    def test_a_silent_block_is_not_a_missing_one(self):
        # Block data0001 (electrode 12) has an empty spikes table: it counts as scanned and silent.
        well = activity_scan.extract_file(self.recording())[0]
        self.assertEqual(int(well.spikes[list(well.electrode).index(12)]), 0)
        self.assertGreater(well.seconds[list(well.electrode).index(12)], 0)

    def test_a_long_list_is_cut_short(self):
        path = self.root / "M1" / "ActivityScan" / "000001" / "data.raw.h5"
        write_recording(path, scan_blocks() * 3)
        with h5py.File(path, "a") as f:
            for key in f["data_store"]:
                del f[f"data_store/{key}/spikes"]
        with self.assertRaisesRegex(ValueError, "and 4 more"):
            activity_scan.extract_file(path)

    # -- amplitudes with no scale ------------------------------------------- #
    def test_no_scale_is_refused_instead_of_called_microvolts(self):
        lsb = "data_store/data0000/settings/lsb"
        for name, kw in (("missing", {"drop": [lsb]}), ("zero", {"change": {lsb: [0.0]}}),
                         ("nan", {"change": {lsb: [np.nan]}})):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "data0000 has no amplitude scale"):
                activity_scan.extract_file(self.recording(**kw))

    def test_a_silent_block_needs_no_scale(self):
        path = self.recording(drop=["data_store/data0001/settings/lsb"])
        self.assertEqual(int(activity_scan.extract_file(path)[0].spikes.sum()), 21)

    def test_the_maxwell_page_refuses_the_same_scan(self):
        path = self.recording(drop=["data_store/data0000/settings/lsb"])
        with self.assertRaisesRegex(ValueError, "no amplitude scale"):
            maxwell_summary.read_scan(path)

    # -- the folder ---------------------------------------------------------- #
    def test_one_refused_recording_does_not_cost_the_others(self):
        self.recording("M1")
        bad = self.recording("M2", drop=["data_store/data0002/spikes"])
        with self.assertLogs(activity_scan.LOG, "ERROR") as log:
            self.main()
        index = self.index()
        self.assertEqual([r["chip_id"] for r in index["runs"]], ["M1"])
        self.assertEqual([f["source"] for f in index["failed"]], [str(bad)])
        self.assertIn("data0002 has no spikes", index["failed"][0]["error"])
        self.assertIn("Not measured", log.output[-1])

    def test_nothing_failed_says_so(self):
        self.recording("M1")
        self.main()
        self.assertEqual(self.index()["failed"], [])

    def test_another_assay_is_never_measured_instead(self):
        self.recording("M1", assay="Network")
        with self.assertLogs(activity_scan.LOG, "ERROR") as log, self.assertRaises(SystemExit) as ctx:
            self.main()
        self.assertIn("No recordings to process", str(ctx.exception.code))
        self.assertIn("Network", log.output[0])              # names the folders that are there
        self.assertFalse(self.out.exists())

    def test_every_assay_on_request(self):
        self.recording("M1", assay="Network")
        self.main("--assay-subfolder", "")
        self.assertEqual(len(self.index()["runs"]), 1)


if __name__ == "__main__":
    unittest.main()
