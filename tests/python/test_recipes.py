"""Custom pipelines: which steps may follow which, the saved recipes, and the
API the Pipelines page uses.

The API part runs only against a throwaway test server (never the live one):

    MEA_TEST_URL=http://localhost:8766 python -m unittest test_recipes
"""
import tempfile
import unittest
from pathlib import Path

import _path  # noqa: F401
import recipes
from test_projects_api import Person, server_up

NF_THEN_STANDARD = {"prepare": "nextflow", "clean": "nextflow", "spikes": "nextflow_ks4",
                    "tidy": "standard", "reports": "standard", "export": "skip"}
ALL_NEXTFLOW = {"prepare": "nextflow", "clean": "nextflow", "spikes": "nextflow_ks4",
                "tidy": "nextflow", "reports": "nextflow", "export": "nextflow"}


class RulesTest(unittest.TestCase):
    def test_the_bench_default_and_whole_pipelines_can_run(self):
        for steps in (recipes.DEFAULT_STEPS, ALL_NEXTFLOW, NF_THEN_STANDARD,
                      {**recipes.DEFAULT_STEPS, "spikes": "standard_ks4", "tidy": "standard"}):
            self.assertEqual(recipes.problems(steps), [], steps)

    def test_nextflow_after_a_standard_step_needs_the_import_step(self):
        steps = {**NF_THEN_STANDARD, "clean": "standard"}
        bad = recipes.problems(steps)
        self.assertIn("import step", bad[0])
        self.assertTrue(bad[0].startswith("Find spikes:"))
        self.assertEqual(recipes.problems(steps, import_ready=True), [])
        # The builder shows the choice greyed out with that reason.
        spikes = next(c for c in recipes.choices(steps) if c["key"] == "spikes")
        nf = next(o for o in spikes["options"] if o["id"] == "nextflow_ks4")
        self.assertFalse(nf["ok"])
        self.assertIn("import step", nf["why"])
        self.assertTrue(next(o for o in spikes["options"] if o["id"] == "standard_ks4")["ok"])

    def test_nextflow_cleans_mea_orchestrations_reading_of_the_well(self):
        # Nextflow's own SpikeInterface loader reads it: no import step needed.
        steps = {**NF_THEN_STANDARD, "prepare": "standard"}
        self.assertEqual(recipes.problems(steps), [])
        p = recipes.plan({"steps": steps, "settings": {}})
        self.assertEqual(p["phases"][0], {"do": "standard", "steps": {"prepare": "standard"}, "from": "maxwell",
                                          "export": ["raw"]})
        self.assertEqual(p["phases"][1], {"do": "nextflow", "stages": ["preprocessing", "sorting"]})
        self.assertEqual((p["dispatch"], p["convert"], p["imports"]), ("raw", False, []))
        all_nf = recipes.plan({"steps": {**ALL_NEXTFLOW, "prepare": "standard"}, "settings": {}})
        self.assertTrue(all_nf["all_stages"], "every later step Nextflow's: one launch")

    def test_spikes_per_electrode_have_no_units_to_tidy(self):
        steps = {**recipes.DEFAULT_STEPS, "tidy": "standard"}
        self.assertIn("no units", recipes.problems(steps)[0])
        self.assertEqual(recipes.problems({**recipes.DEFAULT_STEPS, "tidy": "skip"}), [])

    def test_units_need_tidying_and_spikes_per_electrode_go_no_further_in_nextflow(self):
        self.assertIn("need tidying", recipes.problems({**NF_THEN_STANDARD, "tidy": "skip"}, True)[0])
        for steps in ({**NF_THEN_STANDARD, "export": "nextflow"}, {**ALL_NEXTFLOW, "reports": "standard"}):
            self.assertIn("import step", recipes.problems(steps)[0])
            self.assertEqual(recipes.problems(steps, import_ready=True), [])
        detect = {**recipes.DEFAULT_STEPS, "clean": "nextflow"}
        for later in ({"tidy": "nextflow"}, {"reports": "nextflow"}, {"export": "nextflow"}):
            self.assertIn("spikes per electrode have none", recipes.problems({**detect, **later}, True)[0])

    def test_with_a_sorter_every_step_may_be_either_pipeline(self):
        # The user's ask (12-17): each step independent of the pipeline.
        import itertools
        either = [["standard", "nextflow"], ["standard", "nextflow"], ["standard_ks4", "nextflow_ks4"],
                  ["standard", "nextflow"], ["standard", "nextflow"], ["skip", "nextflow"]]
        for combo in itertools.product(*either):
            steps = dict(zip(recipes.STEP_KEYS, combo))
            self.assertEqual(recipes.problems(steps, import_ready=True), [], steps)
            p = recipes.plan({"steps": steps, "settings": {}})
            # Every Nextflow stage gets the bundle it needs: its own or imported, in order.
            sealed = -1
            for ph in p["phases"]:
                for k in ph.get("kinds", []):
                    self.assertEqual(recipes.SEALED.index(k), sealed + 1, steps)
                    sealed += 1
                for st in ph.get("stages", []):
                    key = next(k for k, v in recipes.NEXTFLOW_STAGE.items() if v == st)
                    if key in recipes.NEEDS:
                        self.assertEqual(sealed, recipes.SEALED.index(recipes.NEEDS[key]), steps)
                    if recipes.STAGE_KIND[st] in recipes.SEALED:
                        sealed = recipes.SEALED.index(recipes.STAGE_KIND[st])
            self.assertEqual(p["dispatch"], "nwb" if steps["prepare"] == "nextflow" else
                             "raw" if p["nextflow"] else None)

    def test_later_steps_say_which_earlier_one_to_fix(self):
        out = recipes.choices({**recipes.DEFAULT_STEPS, "tidy": "standard"})
        self.assertEqual(out[4]["why"], "Change “Tidy up units” first.")
        self.assertTrue(all(not o["ok"] for o in out[4]["options"]))

    def test_unknown_or_missing_choices_are_refused(self):
        self.assertTrue(recipes.problems({**recipes.DEFAULT_STEPS, "spikes": "magic"}))
        self.assertTrue(recipes.problems({k: v for k, v in recipes.DEFAULT_STEPS.items() if k != "reports"}))

    def test_the_plan_runs_nextflow_first_then_mea_orchestration(self):
        p = recipes.plan({"steps": NF_THEN_STANDARD, "settings": {}})
        self.assertEqual(p["phases"], [
            {"do": "nextflow", "stages": ["preprocessing", "sorting"]},
            {"do": "standard", "steps": {"tidy": "standard", "reports": "standard"}, "from": "sorted", "export": []}])
        self.assertEqual(p["standard"], {"tidy": "standard", "reports": "standard"})
        self.assertTrue(p["gpu"] and p["convert"] and not p["all_stages"] and not p["imports"])
        self.assertTrue(recipes.plan({"steps": ALL_NEXTFLOW, "settings": {}})["all_stages"])
        p = recipes.plan({"steps": recipes.DEFAULT_STEPS, "settings": {}})
        self.assertFalse(p["nextflow"] or p["gpu"])
        self.assertEqual(p["phases"][0]["from"], "maxwell")

    def test_with_the_import_step_mea_orchestration_can_go_first(self):
        # The user's example: standard steps first, then Nextflow's.
        steps = {"prepare": "standard", "clean": "standard", "spikes": "nextflow_ks4", "tidy": "nextflow",
                 "reports": "standard", "export": "skip"}
        self.assertTrue(recipes.problems(steps))
        self.assertEqual(recipes.problems(steps, import_ready=True), [])
        p = recipes.plan({"steps": steps, "settings": {}})
        self.assertEqual([ph["do"] for ph in p["phases"]], ["standard", "import", "nextflow", "standard"])
        self.assertEqual(p["phases"][0], {"do": "standard", "steps": {"clean": "standard"}, "from": "maxwell",
                                          "export": ["raw", "recording"]})
        self.assertEqual(p["phases"][1]["kinds"], ["prepared"])
        self.assertEqual(p["phases"][2]["stages"], ["sorting", "analysis"])
        self.assertEqual(p["phases"][3]["from"], "analyzed")
        self.assertEqual((p["dispatch"], p["convert"]), ("raw", False),
                         "Nextflow starts from MEA-Analysis's reading of the well")
        # A standard sorting: both imports, unless Nextflow cleaned the signal.
        both = {**steps, "spikes": "standard_ks4", "reports": "nextflow", "export": "nextflow"}
        self.assertEqual(recipes.plan({"steps": both, "settings": {}})["imports"], ["prepared", "sorted"])
        sorted_only = {**both, "prepare": "nextflow", "clean": "nextflow"}
        p = recipes.plan({"steps": sorted_only, "settings": {}})
        self.assertEqual(p["imports"], ["sorted"])
        self.assertEqual(p["phases"][1]["export"], ["sorting"])
        # Tidied units and reports too: each kind Nextflow lacks, in order.
        tidy = {**steps, "spikes": "standard_ks4", "tidy": "standard", "reports": "nextflow"}
        self.assertEqual(recipes.plan({"steps": tidy, "settings": {}})["imports"], ["prepared", "sorted", "analyzed"])
        reports = {**sorted_only, "tidy": "nextflow", "reports": "standard"}
        p = recipes.plan({"steps": reports, "settings": {}})
        self.assertEqual([ph["do"] for ph in p["phases"]],
                         ["nextflow", "standard", "import", "nextflow", "standard", "import", "nextflow"])
        self.assertEqual((p["imports"], p["phases"][4]["export"]), (["sorted", "reported"], ["report"]))

    def test_settings_are_checked_and_default(self):
        s = recipes.clean_settings(NF_THEN_STANDARD, {"spikes.nextflow_ks4": {"batch_size": "30000"},
                                                      "clean.standard": {"x": 1}, "spikes.nextflow_ks4x": {}})
        self.assertEqual(s["spikes.nextflow_ks4"], {"batch_size": 30000})
        self.assertEqual(s["clean.nextflow"]["motion"], "skip")
        self.assertNotIn("clean.standard", s)
        for bad in ({"spikes.nextflow_ks4": {"batch_size": 10}},
                    {"spikes.nextflow_ks4": {"batch_size": ""}},
                    {"clean.nextflow": {"motion": "sideways"}}):
            with self.assertRaises(ValueError):
                recipes.clean_settings(NF_THEN_STANDARD, bad)
        # MEA-Analysis's own Kilosort may pick its batch size itself.
        s = recipes.clean_settings({**recipes.DEFAULT_STEPS, "spikes": "standard_ks4", "tidy": "standard"},
                                   {"spikes.standard_ks4": {"batch_size": ""}})
        self.assertIsNone(s["spikes.standard_ks4"]["batch_size"])

    def test_the_results_folder_changes_with_what_the_recipe_does(self):
        a = {"name": "Mix A", "steps": NF_THEN_STANDARD, "settings": recipes.default_settings(NF_THEN_STANDARD)}
        b = {**a, "settings": recipes.clean_settings(NF_THEN_STANDARD,
                                                    {"spikes.nextflow_ks4": {"batch_size": 30000}})}
        self.assertNotEqual(recipes.folder_name(a), recipes.folder_name(b))
        self.assertTrue(recipes.folder_name(a).startswith("Mix-A-"))
        self.assertEqual(recipes.folder_name(a), recipes.folder_name({**a, "id": "other"}))
        self.assertRegex(recipes.folder_name({**a, "name": "../../x"}), r"^x-[0-9a-f]{6}$")

    def test_summary_names_who_does_what(self):
        self.assertEqual(recipes.summary(NF_THEN_STANDARD),
                         "Nextflow: prepare, clean, spikes · MEA Orchestration: tidy, reports")


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = recipes.RecipeStore(Path(tmp.name) / "recipes.sqlite")

    def test_save_list_change_and_remove(self):
        r = self.store.save(name="  NF sort,  standard  bursts ", steps=NF_THEN_STANDARD, settings={}, by="Ana")
        self.assertEqual(r["name"], "NF sort, standard bursts")
        self.assertEqual((r["created_by"], r["steps"]), ("Ana", NF_THEN_STANDARD))
        self.assertEqual(r["settings"]["spikes.nextflow_ks4"]["batch_size"], 25000)
        self.assertEqual([x["id"] for x in self.store.list()], [r["id"]])
        r2 = self.store.save(name="NF sort, standard bursts", steps=NF_THEN_STANDARD,
                             settings={"spikes.nextflow_ks4": {"batch_size": 30000}}, by="Bo", recipe_id=r["id"])
        self.assertEqual((r2["updated_by"], r2["created_by"]), ("Bo", "Ana"))
        self.assertNotEqual(r2["folder"], r["folder"])
        self.assertTrue(self.store.delete(r["id"]))
        self.assertIsNone(self.store.get(r["id"]))
        self.assertFalse(self.store.delete(r["id"]))

    def test_refuses_what_cannot_run_a_taken_name_and_no_name(self):
        self.store.save(name="Mine", steps=recipes.DEFAULT_STEPS, settings={}, by="Ana")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.store.save(name="mine", steps=ALL_NEXTFLOW, settings={}, by="Bo")
        with self.assertRaisesRegex(ValueError, "name"):
            self.store.save(name=" ", steps=ALL_NEXTFLOW, settings={}, by="Bo")
        with self.assertRaisesRegex(ValueError, "import step"):
            self.store.save(name="Std then NF", steps={**NF_THEN_STANDARD, "clean": "standard"},
                            settings={}, by="Bo")
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            self.store.save(name="Gone", steps=ALL_NEXTFLOW, settings={}, by="Bo", recipe_id="r-none")

    def test_a_run_keeps_its_recipe_as_it_was(self):
        r = self.store.save(name="Mine", steps=NF_THEN_STANDARD, settings={}, by="Ana")
        snap = recipes.snapshot(r)
        self.store.save(name="Mine", steps=ALL_NEXTFLOW, settings={}, by="Ana", recipe_id=r["id"])
        self.assertEqual(snap["steps"], NF_THEN_STANDARD)
        self.assertNotIn("created_by", snap)


@unittest.skipUnless(server_up(), "needs MEA_TEST_URL (a throwaway test server)")
class RecipesApiTest(unittest.TestCase):
    def setUp(self):
        self.ana = Person("Ana Test", "ana.test@lab.edu")
        self.made = []

    def tearDown(self):
        import urllib.request
        from test_projects_api import URL
        for rid in self.made:
            req = urllib.request.Request(f"{URL}/api/recipes/{rid}", method="DELETE")
            try:
                self.ana.opener.open(req, timeout=30)
            except Exception:                               # noqa: BLE001
                pass

    def test_the_builder_checks_and_saves(self):
        code, r = self.ana.call("/api/recipes")
        self.assertEqual(code, 200, r)
        self.assertEqual([s["key"] for s in r["steps"]], list(recipes.STEP_KEYS))
        code, r = self.ana.call("/api/recipes/check", {"steps": {**NF_THEN_STANDARD, "clean": "standard"}})
        self.assertEqual(code, 200)
        self.assertTrue(r["problems"])
        self.assertIsNone(r["plan"])
        code, r = self.ana.call("/api/recipes/check", {"steps": NF_THEN_STANDARD})
        self.assertEqual((r["problems"], r["plan"]["phases"][-1]["from"]), ([], "sorted"))
        code, r = self.ana.call("/api/recipes", {"name": "API test mix", "steps": NF_THEN_STANDARD,
                                                 "settings": {"spikes.nextflow_ks4": {"batch_size": 30000}}})
        self.assertEqual(code, 200, r)
        self.made.append(r["recipe"]["id"])
        self.assertEqual(r["recipe"]["created_by"], "Ana Test")
        code, r = self.ana.call("/api/recipes", {"name": "API test mix", "steps": ALL_NEXTFLOW})
        self.assertEqual(code, 400)
        self.assertIn("already exists", r["detail"])

    def test_queueing_needs_a_saved_recipe(self):
        code, r = self.ana.call("/api/queue/inspect", {"folders": ["/nowhere"], "lane": "custom"})
        self.assertEqual(code, 400)
        code, r = self.ana.call("/api/queue/inspect", {"folders": ["/nowhere"], "lane": "custom",
                                                       "recipe_id": "r-none"})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
