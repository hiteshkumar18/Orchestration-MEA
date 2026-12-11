# Nextflow lane (Varda's pipeline)

A second way to analyse a recording date: Varda's MEA-ephys pipeline
(`MEA-ephys-pipeline_UCD`, Nextflow) instead of, or as well as, the Bench's own
MEA-Analysis. It is offered only when someone adds dates by hand
(**Add recordings → Pipeline: MEA Bench / Nextflow (Varda) / Both**). Watched
projects and the Master Sheet always use the Bench's own analysis.

Off until **Settings → Where analyses run → Offer Varda's Nextflow pipeline** is
on, which needs the cluster.

## What a Nextflow date does

One Slurm job per date (`orchestration/nextflow_lane.py`), on any cluster computer,
with its GPU booked:

1. copy the date's Network recordings from the NAS to that computer's fast disk;
2. list each recording's wells (h5py) and write the converter's inputs
   (`recordings.json`, `unit-bindings.json`, `conversion.json`): one unit per well,
   named `<project>_<date>_<chip>_<run>_<well>`;
3. Maxwell conversion (`main_conversion.nf`), then every scientific stage
   (`main_stages.nf --stage all`) with the CUDA 12.8 Kilosort4 image. Kilosort4
   waits until the GPU has `nextflow_gpu_free_gb` free (labtower1's GPU is shared
   with work outside Slurm) for at most `nextflow_gpu_wait_minutes`;
4. copy each well's final bundle and Nextflow's own reports to the shared folder,
   check the copy, and only then delete the scratch copy. The Bench then copies them
   into the Nextflow results folder and checks that copy too.

The job prints a line every 10 minutes: Varda's packaging steps can be silent for
an hour, and the Bench stops a job whose log goes quiet for `stall_minutes`.

A stop or hold ends Nextflow and its tasks. A run cut by a Bench restart comes back
in its own lane.

## Layout

```
<nextflow_output_dir>/<project>/<date>/
    bundles/<unit>.exported/        each well's final bundle (every stage's views)
    nextflow/<job token>/           trace, report and timeline, Nextflow logs, run output
<nextflow_output_dir>/<project>/orchestration_logs/   the Bench's log of each run
```

`nextflow_output_dir` (default `/mnt/MaxwellData_Backup/MEA_Analysis_Nextflow`)
must not be inside the Bench's results folder. The standard report and the
first-look report read the Bench's own results only, so they leave Nextflow runs out.

## Settings (job.json)

| Setting | Default | |
|---|---|---|
| `nextflow_enabled` | false | on the Settings page |
| `nextflow_output_dir` | `/mnt/MaxwellData_Backup/MEA_Analysis_Nextflow` | on the Settings page |
| `nextflow_max_jobs` | 1 | dates on the cluster at once; on the Settings page |
| `nextflow_root` | `/mnt/mea-cluster/nextflow` | shared setup: `mea_env.sh`, Java, Nextflow, the pipeline checkout, `containers/` |
| `nextflow_cpus`, `nextflow_mem_gb` | 16, 32 | postprocessing ran out of memory in a 16 GB job |
| `nextflow_hours` | 24 | the cluster's limit |
| `nextflow_gpu_free_gb`, `nextflow_gpu_wait_minutes` | 12, 120 | |
| `nextflow_stage_args` | README_LOCAL.md's example run | `--motion skip --denoising cmr`, CUDA, `params_no_motion.json` |

## Not settled yet

- **A date in one job does not fit the cluster's 24-hour limit** at today's speed
  (about 4–5 hours per well with Varda's checks at every stage). One job per well,
  or per stage, is the alternative; to be decided.
- **The stages' scientific settings** (`nextflow_stage_args`) are README_LOCAL.md's
  example; to be confirmed with Varda.
- **The final bundle as the result to keep** is untested past sorting: the stages
  after it have not run on a real well yet (they need a 32 GB job).
- `MEA_SCIENCE_VERIFY=once` (fork branch `perf/verify-science-once`) is not used
  until Varda decides on it.
