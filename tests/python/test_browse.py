"""The folder picker: partly typed paths are completed, big folders do not
hang it. Against a running test server (never the live one):

    MEA_TEST_URL=http://localhost:8766 python -m unittest test_browse

Builds its own folders in a temporary directory; reads nothing else.
"""
import shutil
import tempfile
import unittest
from pathlib import Path

from test_api import call, up


@unittest.skipUnless(up(), "no test server")
class BrowseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="mea-browse-"))
        proj = cls.root / "KohlLab" / "Canine_10012026"
        for d in ("261001", "261002"):
            run = proj / d / "M001" / "Network" / "000001"
            run.mkdir(parents=True)
            (run / "data.raw.h5").write_bytes(b"")
        (cls.root / "SadeghLab").mkdir()
        (cls.root / "Sandbox").mkdir()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root)

    def browse(self, path, **kw):
        code, d, _ = call("/api/browse", {"path": path, **kw})
        self.assertEqual(code, 200, d)
        return d

    def test_existing_path_unchanged(self):
        d = self.browse(str(self.root))
        self.assertEqual(d["path"], str(self.root))
        self.assertEqual([e["name"] for e in d["entries"]], ["KohlLab", "SadeghLab", "Sandbox"])
        self.assertEqual(d["note"], "")

    def test_partial_path_is_completed(self):
        d = self.browse(f"{self.root}/koh/can")
        self.assertEqual(d["path"], str(self.root / "KohlLab" / "Canine_10012026"))
        self.assertEqual([(e["name"], e["is_run"]) for e in d["entries"]],
                         [("261001", True), ("261002", True)])

    def test_several_matches_are_offered(self):
        d = self.browse(f"{self.root}/sa")
        self.assertEqual(d["path"], str(self.root))
        self.assertEqual([e["name"] for e in d["entries"]], ["SadeghLab", "Sandbox"])
        self.assertIn("Several folders", d["note"])

    def test_missing_folder_shows_nearest(self):
        d = self.browse(f"{self.root}/KohlLab/nothing_here")
        self.assertEqual(d["path"], str(self.root / "KohlLab"))
        self.assertIn("no folder", d["note"])

    def test_budget_lists_names_without_waiting(self):
        d = self.browse(str(self.root / "KohlLab"), budget=0)
        self.assertEqual([(e["name"], e["is_run"]) for e in d["entries"]], [("Canine_10012026", None)])
        self.assertEqual(d["unchecked"], 1)

    def test_project_check_completes_a_partial_path(self):
        code, d, _ = call("/api/projects/check", {"path": f"{self.root}/kohl/can"})
        self.assertEqual(code, 200)
        self.assertEqual(d["path"], str(self.root / "KohlLab" / "Canine_10012026"))
        self.assertEqual(d["kind"], "project")


if __name__ == "__main__":
    unittest.main()
