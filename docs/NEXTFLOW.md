# Nextflow lane (Varda's pipeline)

A second way to analyse a recording date: Varda's MEA-ephys pipeline
(`MEA-ephys-pipeline_UCD`, Nextflow) instead of, or as well as, the Bench's own
MEA-Analysis. It is offered only when someone adds dates by hand
(**Add recordings → Pipeline: MEA Bench / Nextflow (Varda) / Both**). Watched
projects and the Master Sheet always use the Bench's own analysis.

Off until **Settings → Where analyses run → Offer Varda's Nextflow pipeline** is
on, which needs the cluster.

## What a Nextflow date does

A well takes hours (Varda's checks at every stage: on 2026-12-11, packaging 31 min
and its check 10 min before Kilosort4), so a whole date does not fit the cluster's
24-hour limit. The Bench lists the date's wells (reading only the well lists of its
Network recordings) and sends **one Slurm job per well**, `nextflow_max_jobs` at once,
each to a computer in `nextflow_nodes` that none of the date's wells is on (labtower1
and labtower2), with its GPU booked. Wells whose final bundle is
already in the results folder are kept and not sent. The date is done when every
well is; a failed well is named, and queueing the date again sends only the wells
without a bundle. One Nextflow date runs at a time.

Each well's job (`orchestration/nextflow_lane.py`):

1. copy the well's recording from the NAS to that computer's fast disk;
2. write the converter's inputs (`recordings.json`, `unit-bindings.json`,
   `conversion.json`) for that well, unit `<project>_<date>_<chip>_<run>_<well>`;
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
<nextflow_output_dir>/<project>/orchestration_logs/   the Bench's log of each run, and one per well
```

`nextflow_output_dir` (default `/mnt/MaxwellData_Backup/MEA_Analysis_Nextflow`)
must not be inside the Bench's results folder. The standard report and the
first-look report read the Bench's own results only, so they leave Nextflow runs out.

## Settings (job.json)

| Setting | Default | |
|---|---|---|
| `nextflow_enabled` | false | on the Settings page |
| `nextflow_output_dir` | `/mnt/MaxwellData_Backup/MEA_Analysis_Nextflow` | on the Settings page |
| `nextflow_max_jobs` | 2 | wells on the cluster at once; on the Settings page |
| `nextflow_nodes` | `benshalom-labtower1`, `benshalom-labtower2` | the computers Nextflow may use, one well on each at a time; empty = any. The cluster client names one computer per job and cannot leave one out, so the Bench picks |
| `nextflow_ks4_params`, `nextflow_ks4_batch_size` | `scripts/params_no_motion.json`, 25000 | Kilosort4's settings, passed as `--params_file` with only `batch_size` replaced, the same on every computer |
| `nextflow_root` | `/mnt/mea-cluster/nextflow` | shared setup: `mea_env.sh`, Java, Nextflow, the pipeline checkout, `containers/` |
| `nextflow_cpus`, `nextflow_mem_gb` | 16, 32 | postprocessing ran out of memory in a 16 GB job |
| `nextflow_hours` | 24 | the cluster's limit |
| `nextflow_gpu_free_gb`, `nextflow_gpu_wait_minutes` | 10, 120 | an idle 12 GB card shows a little under 12 free |
| `nextflow_stage_args` | README_LOCAL.md's example run | `--motion skip --denoising cmr`, CUDA |

## Not settled yet

- **BenShalomLabServer is left out** (`nextflow_nodes`). With the same settings and the same
  well, Kilosort4 on the two towers agrees at a median 0.993 per unit (as close as the 5090
  run twice, 0.998); the server agrees with either at 0.957 and with itself at 0.998
  (about 1% fewer spikes). Its log parts from the towers' at the first clustering (2,670
  clusters against 2,720-2,731). Its card is the same model, board and BIOS as labtower2's.
  Ruled out on 2026-12-13: AVX-512 in PyTorch, NumPy, MKL and OpenBLAS; faiss's AVX-512
  build (`FAISS_OPT_LEVEL=avx2`); the driver's PTX compiler (`CUDA_DISABLE_PTX_JIT=1`).
  Left: its NVIDIA driver (580, closed module; the towers run 595 open), Xeon vs i9.

- **Kilosort4's batch size.** Varda's 60000 does not fit a 12 GB card on a whole MaxTwo
  well (1,020 channels): it ran out of graphics memory on the RTX 3060 with 11.7 GB free.
  Measured on one well (KCNT1 240430 M07299 000059 well000) against the 5090 at 60000:
  batch 25000 on a 3060 gave the same spike count (888,554 vs 888,512) and a median
  per-unit agreement of 0.92; 20000 gave 0.81 and 30000 0.89 (30000 used 11.9 of 12 GB).
  At 25000 the 5090 and labtower2's 3060 agree at 0.993 and the 5090 itself agrees with
  its own 60000 at 0.92, so the batch, not the card, moves the result: every computer
  runs 25000, the 5090 too. To be confirmed with Varda.
- **The stages' scientific settings** (`nextflow_stage_args`) are README_LOCAL.md's
  example; to be confirmed with Varda.
- **The final bundle as the result to keep** is untested past sorting: the stages
  after it have not run on a real well yet (they need a 32 GB job).
- `MEA_SCIENCE_VERIFY=once` (fork branch `perf/verify-science-once`) is not used
  until Varda decides on it.
