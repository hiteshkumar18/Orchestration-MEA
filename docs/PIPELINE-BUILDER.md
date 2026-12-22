# Custom pipelines (the pipeline builder)

People build their own pipeline from the steps of both pipelines, save it by
name on the **Pipelines** page, and pick it under **Add recordings**
(Pipeline → Custom pipelines). Asked for by Hitesh on 2026-12-16: "a couple of
initial blocks from the standard pipeline, and then a couple of blocks from
Nextflow". Code: `orchestration/recipes.py` (steps, rules, saved recipes),
`orchestration/custom_lane.py` (the cluster job), `watcher.py` (lane
`custom`, job `custom`), `api.py` (`/api/recipes…`), `static/app.jsx`
(`Pipelines`, `PipelineBuilder`).

## The six steps

| Step | MEA Orchestration (MEA-Analysis) | Nextflow | Skip |
|---|---|---|---|
| 1. Prepare recording | read the Maxwell file | convert each well to NWB | – |
| 2. Clean the signal | 300 Hz high-pass, local median reference | Nextflow preprocessing (motion, denoising, filter) | – |
| 3. Find spikes | per electrode (5 × noise), or Kilosort 4.1.1 | Kilosort 4.0.38 (its image, batch 25000) | – |
| 4. Tidy up units | optional UnitMatch merge, analyzer + quality metrics | postprocessing, curation, unit classifier | per-electrode spikes only |
| 5. Bursts and reports | curation, network bursts, rasters, plots | Nextflow reports and bursts | – |
| 6. NWB export | – | raw, LFP and units NWB | ✓ |

Settings a person may change sit under each step's **Advanced** (defaults =
what each pipeline does now): Nextflow cleaning (motion, denoising, filter),
both Kilosorts' batch size, UnitMatch merging, curation and raster order.
MEA-Analysis's cleaning and per-electrode detection have no settings of their
own (fixed in its code).

## What may follow what

Each step hands something on; the next step must be able to start from it
(`recipes.choices`). The builder greys out what cannot follow, with the reason.
Asked for by Hitesh on 2026-12-17: "each step should be independent of the
pipeline". With a sorter in step 3 (either Kilosort), every one of the 64 ways
of picking the pipeline for each step can run
(`test_recipes.test_with_a_sorter_every_step_may_be_either_pipeline`):

- MEA Orchestration after Nextflow: MEA-Analysis reads what Nextflow handed on
  (its NWB file, or the cleaned recording, sorting or analyzer of its last
  sealed bundle) with SpikeInterface.
- Nextflow after MEA Orchestration's step 1: Nextflow's dispatcher reads
  MEA-Analysis's reading of the well (saved as a raw binary file with its
  probe; her dispatch check refuses SpikeInterface folder files) with its own
  SpikeInterface loader (`custom_lane.RAW_DISPATCH`). No import step; her
  results collector needed one fix for such a recording (it re-pointed
  `file_path` and `folder_path` but not a binary recording's `file_paths`),
  on the fork branch with the imports.
- Nextflow after MEA Orchestration's later steps: Nextflow's stages pass
  **sealed bundles** and take only their own (each bundle carries every
  earlier stage's completion records, history and fingerprints, checked
  again by the next stage). The import steps drafted for the Nextflow pipeline
  (fork branch `feat/import-outside-results`, docs/IMPORTING_OUTSIDE_RESULTS.md
  there) seal MEA Orchestration's **cleaned recording** (`import_prepared`),
  **Kilosort sorting** (`import_sorted`), **tidied units** with its curation
  (`import_analyzed`) or **reports** (`import_reported`) into the bundle that
  stage would have made; `recipes.plan` imports each kind Nextflow lacks, in
  order. Off until those steps are in the pipeline the bench runs
  (`nextflow_import_ready`).

What cannot follow, whichever pipeline:

- Spikes per electrode (MEA Orchestration's detection) have no units: step 4
  is skipped, step 5 is MEA Orchestration's, and there is no NWB export.
- Sorted units are tidied before their reports (step 4 cannot be skipped
  after Kilosort).

## How a run goes

One cluster job per well, 16 CPUs and 32 GB, with the GPU only when a Kilosort
step is in the recipe; one custom date at a time, at most `nextflow_max_jobs`
wells at once. A recipe with any Nextflow step runs on labtower1 or labtower2
only (`nextflow_nodes`); one of MEA Orchestration's steps only may use any
cluster computer, as the standard lane does. `recipes.plan` turns a recipe into
phases in order, as many as the recipe switches pipelines: MEA-Analysis steps,
imports, Nextflow stages, MEA-Analysis again, and so on. The job
(`custom_lane.job_script`):

1. copies the well's recording to the computer's fast disk, under
   `<project>/<date>/`, so MEA-Analysis names its results as usual;
2. when step 1 is Nextflow's, Nextflow's conversion first (its stages start
   from that NWB); when step 1 is MEA Orchestration's and a Nextflow step
   follows, MEA-Analysis reads the well and saves it for Nextflow's dispatcher.
   Then the phases: each Nextflow stage on its own (`main_stages.nf --stage
   <stage>`, given the bundle the one before published; `--stage all` when
   every later step is Nextflow's); an import (`--stage import_prepared`,
   `import_sorted`, `import_analyzed`, `import_reported`, given what the
   MEA-Analysis phase before it saved in `outside/`: `recording`, `sorting`,
   `tidied` (its analyzer and its curation as its reports apply it: quality
   thresholds, then the duplicate check where MEA-Analysis has it) or
   `report`);
3. copies Nextflow's last bundle to the results, as sealed, before anything
   else reads it;
4. MEA-Analysis's part (`STANDARD_STEPS`, run with the computer's analysis
   Python): `MEAPipeline` as MEA-Analysis defines it, given Nextflow's cleaned
   recording through its own `preprocessed_recording` option, its sorting or
   its analyzer (waveforms, which MEA-Analysis's reports plot, are computed in
   the scratch copy). Nextflow's NWB is read with SpikeInterface's NWB reader;
   MEA-Analysis's own `read_nwb(..., load_if_exists=True)` does not work with
   SpikeInterface 0.103. Channels read from Nextflow's NWB (`ch<N> elec<M>`) are
   renamed `<N>`, the Maxwell file's names, so results compare with every
   standard result. A second MEA-Analysis phase writes to `standard-2/`.
   MEA-Analysis is never changed;
5. copies MEA-Analysis's results and the logs, writes `done.json` (every file
   with its size) only when everything worked, and deletes the scratch copy
   once the copy is checked.

Exit codes beyond the Nextflow lane's: 90, MEA Orchestration's steps failed.

Note (2026-12-16): MEA-Analysis's own spike detection is not reproducible on
wells with noisy electrodes (its noise estimate uses unseeded random slices),
so two runs of the same standard steps can differ on those electrodes; the
custom lane inherits that, it does not cause it. See the handoff, to-do 12.

Note (2026-12-16): Nextflow's tidying removes duplicate units (one neuron split
in two by Kilosort); MEA-Analysis's curation kept them, and one duplicate moved
a well's network bursts from 295 to 64. MEA-Analysis branch
`feat/duplicate-unit-check` rejects them the same way; with it, MEA-Analysis's
tidying of Nextflow's sorting gave the same units and bursts as Nextflow's own.
See the handoff, to-do 13.

## Where results go

`<custom results>/<project>/<date>/<recipe folder>/<well>/`, the folder named
after the recipe and six hex characters of its steps and settings:
`recipe.json` (what it ran with), `nextflow/<unit>.<kind>/` (Nextflow's last
bundle), `standard/…` (MEA-Analysis's folder), `logs/`, `done.json`. Never in
MEA Orchestration's or Nextflow's results. Changing a recipe gives a new
folder; dates already added keep the recipe they were added with (also on
Resume and Analyse again, `keep_recipe`). A date counts as analysed only with
the same recipe.

Settings: `custom_enabled` (off), `custom_output_dir`, `nextflow_import_ready`
(off). The run history keeps each run's recipe (`settings.recipe`).

## Tested

- `tests/python/test_recipes.py`: the rules, settings, results folder, saved
  recipes (and the API against a test server).
- `tests/python/test_custom_lane.py`: the job script with stand-ins for
  Nextflow and MEA-Analysis: each kind of recipe, stage order and bundles,
  hand-over, GPU wait, failures, `done.json`.
- `tests/python/test_custom_bench.py`: through the Bench on the fake cluster.
- `tests/pipelines_ui.js`: the Pipelines page, builder, Add recordings, Progress.
- Real data: on the test bench, single-well copies of real recordings (see
  the handoff for what ran and what was compared).
