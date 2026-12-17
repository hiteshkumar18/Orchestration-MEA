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

- Nextflow's stages pass **sealed bundles** and take only their own (each
  bundle carries every earlier stage's completion records, history and
  fingerprints, checked again by the next stage). So for now **Nextflow steps
  come first and MEA Orchestration's after them**.
- A standard step followed by a Nextflow one needs the import step drafted for
  the Nextflow pipeline (fork branch `feat/import-outside-results`,
  docs/IMPORTING_OUTSIDE_RESULTS.md there): it takes MEA Orchestration's
  **cleaned recording** (before Nextflow's Kilosort) or **Kilosort sorting**
  (before Nextflow's tidying). Tidied units cannot be imported (Nextflow's
  analyzed bundle needs its own curation). Off until that step is in the
  pipeline the bench runs (`nextflow_import_ready`).
- Nextflow cleaning needs Nextflow's NWB (step 1 Nextflow).
- Spikes per electrode have no units: step 4 is skipped and step 5 is MEA
  Orchestration's.
- MEA Orchestration's reports need tidied units (its analyzer, or Nextflow's).
- NWB export needs every earlier step done by Nextflow.

## How a run goes

One cluster job per well, 16 CPUs and 32 GB, with the GPU only when a Kilosort
step is in the recipe; one custom date at a time, at most `nextflow_max_jobs`
wells at once. A recipe with any Nextflow step runs on labtower1 or labtower2
only (`nextflow_nodes`); one of MEA Orchestration's steps only may use any
cluster computer, as the standard lane does. `recipes.plan` turns a recipe into
phases in order: MEA-Analysis steps, an import, Nextflow stages, MEA-Analysis
again. The job (`custom_lane.job_script`):

1. copies the well's recording to the computer's fast disk, under
   `<project>/<date>/`, so MEA-Analysis names its results as usual;
2. with any Nextflow step, Nextflow's conversion first (its stages start from
   its own dispatched NWB, whatever reads the recording first); then the phases:
   each Nextflow stage on its own (`main_stages.nf --stage <stage>`, given the
   bundle the one before published; `--stage all` when every step is
   Nextflow's); an import (`--stage import_prepared` / `import_sorted`, given
   what the MEA-Analysis phase before it saved in `outside/`);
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
