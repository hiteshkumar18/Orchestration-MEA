# Orchestration-MEA

Automation and analysis layer for the MEA pipeline. Watches for completed
MaxWell recordings, runs the analysis automatically, and adds whole-array
ActivityScan extraction that the pipeline itself does not perform.

Drives [`MEA-Analysis`](https://github.com/hiteshkumar18/MEA-Analysis) without
modifying it.

**New lab member, not a programmer?** Start with the step-by-step
[user guide](docs/USER-GUIDE.md): installing, opening the control page,
analysing recordings and getting reports from an AI.

**Running this on real data?** Read
[docs/FIELD-NOTES.md](docs/FIELD-NOTES.md) first. It covers where the time
actually goes, the failure modes seen in production and why each fix is shaped
the way it is, a debugging playbook, and the handful of things that look like
bugs but are not.

---

## Relationship to MEA-Analysis

This repository **never imports** MEA-Analysis. It:

* invokes `run_pipeline_driver.py` as a subprocess, exactly as a person would,
* reads the output and checkpoint files the pipeline writes,
* and treats the recording folders as read-only.

That means the analysis repo stays untouched, the two version independently, and
this layer works against any MEA-Analysis checkout you point it at.

The cost of that independence is a contract in two places — the driver's
command-line options and its checkpoint format. Both are mirrored here and
**checked at startup**, so an upstream rename shows up as a warning instead of a
malformed command weeks later:

```
MEA-Analysis: /home/you/MEA-Analysis (main @ 41c05b95)
Driver option contract: OK
```

If it has drifted:

```
Driver option contract: 2 difference(s) vs run_pipeline_driver.py
  --raster-sort: in the UI but not in run_pipeline_driver.py (removed or renamed upstream)
  --brand-new-flag: new driver option not exposed in the UI
```

Use `--strict` to refuse to start in that state.

---

## Install

No Docker, no root, nothing system-wide.

```bash
git clone https://github.com/<you>/Orchestration-MEA.git
cd Orchestration-MEA

./setup.sh          # installs into the environment MEA-Analysis already runs in
./run.sh
```

`setup.sh` finds the interpreter that can already import the analysis stack and
adds only `fastapi` and `uvicorn` to it — two packages, not a second 10 GB
environment. It then writes `config.env` and verifies the link:

```
MEA-Analysis: /home/you/MEA-Analysis
Looking for the environment MEA-Analysis runs in
  /usr/bin/python3  →  has the analysis stack
Installing into the pipeline's environment
Verifying
  driver options mirrored: 39
  INFO  Driver option contract: OK
  pipeline interpreter: /usr/bin/python3 [auto-detected] — OK
```

**Why shared by default.** The pipeline is launched as a subprocess, so it needs
an interpreter with `pandas`, `torch`, `kilosort` and `spikeinterface`. Running
this tool in the same environment means that is true by construction, with
nothing to configure.

Only `fastapi`/`uvicorn` are installed, with `--upgrade-strategy only-if-needed`,
so the pinned scientific stack the pipeline depends on is not disturbed.

**Separate environment** — for a machine without the pipeline installed:

```bash
./setup.sh --separate      # own .venv; UI + activity scan work, spike sorting does not
./setup.sh --python /path/to/pipeline/env    # or name the environment explicitly
```

The MEA checkout is located in this order: `--mea-repo` → `$MEA_REPO` →
`config.env` → a sibling `../MEA-Analysis`. An explicitly given path is never
silently overridden — if it has no driver, that is an error rather than a reason
to fall back to a different checkout.

Reach the UI over an SSH tunnel, or run it as one shared page for the lab with
`UI_HOST=0.0.0.0` (see docs/DEPLOYMENT.md). Users sign in with a name and email
— no password: it records who started each run and who did what, it does not
keep anyone out. Over a tunnel:

```bash
ssh -N -L 8000:127.0.0.1:8000 user@server        # macOS/Linux, and Windows PowerShell
```

Folder selection works the same from any client — the picker lists directories
on the *server* and returns *server* paths, so there is nothing to install on
Windows, macOS, or Linux. Windows/PuTTY setup and the optional native file
manager dialog are covered in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#4-connecting-from-your-own-computer).

To keep it running: `tmux new -s mea './run.sh'`, or install the systemd user
service in [docs/](docs/orchestration-mea.service). See
[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

---

## What it does

### Watcher

Detects when a recording folder has finished being written, then dispatches the
analyses. A folder is only dispatched when:

1. it contains a recording (`data.raw.h5`),
2. MaxWell wrote a `finished=` marker into `mxassay.metadata` (optional, checked
   per assay), and
3. **quiescence** — nothing under the folder changed across two polls separated
   by the settle window.

Quiescence is what actually proves a multi-GB copy finished; the MaxWell marker
only says the recording completed on the rig. Polling is used rather than
inotify because inotify is unreliable across NFS, CIFS, and bind mounts.

If the copy finished *before* you started watching, enable **Folders already
here are ready** to skip that wait for folders present at start. Later arrivals
still get the full window.

**On the lab's Slurm cluster.** With `executor: "slurm"` (Settings → Where
analyses run), each date's Network analysis is one job in the lab's `mea`
queue, submitted through `/usr/local/bin/mea-slurm` and run as `lab-jobs` on
whichever computer is free (`orchestration/slurm_backend.py`). The job copies
the recordings to that computer's SSD, runs the pipeline there, and copies the
results to the shared folder, checked, before deleting its scratch; the bench
then copies them into the results folder, checked again. Job ids are saved
before anything else, so a restart follows jobs instead of resubmitting, and
Hold/Stop cancel the Slurm job. See `docs/CLUSTER.md`.

**Several projects at once.** The watcher scans a list of project folders
(`watch_dirs` in `job.json`; Settings → Watched projects), each recorded with
who added it, and paused or active. Anyone signed in can add, pause or remove
one while analyses run, through `/api/projects/{check,add,pause,remove}`.
Adding checks the folder first: the lab folder, the outer `<project>` folder
and a date folder are refused with the right folder suggested. Dates found by
the scan are credited to whoever added their project. A config saved with the
older single `watch_dir` becomes the first entry of the list on load. Every
watched folder, paused or not, is covered by the read-only guards: nothing may
be written or deleted inside any of them.

### Two independent analyses

|  | Network | Activity scan |
|---|---|---|
| Runs | `run_pipeline_driver.py` (external) | `orchestration/activity_scan.py` |
| Reads | `<chip>/Network/<run>/data.raw.h5` | `<chip>/ActivityScan/<run>/data.raw.h5` |
| Does | Spike detection + bursts (default), or Kilosort4 + curation | Whole-array maps, QC, network bursts |
| Needs | CPU; minutes per well (GPU and ~1 h/well with sorting on) | CPU only; seconds per chip |

**Spike sorting is off by default.** Network jobs run the driver with
`--skip-spikesorting`: threshold-crossing detection and burst analysis per
electrode channel, no GPU. Untick *Skip spike sorting* under Configuration →
Sorting to run Kilosort4 instead. With sorting off the GPU check is skipped, and
a well counts as complete once its `network_results.json` exists — the
pipeline does not advance the checkpoint past preprocessing in this mode.

They are enabled separately, tracked separately, and fail independently. Each
appears as its own row in the UI.

**Concurrency is per analysis type.** Extra jobs queue and show as **Queued**,
and a configurable GPU cooldown covers CUDA not having released memory by the
time the next job starts.

How many Network jobs fit at once depends on the card, so measure rather than
assume. On an RTX 5090 this dataset peaks at 7.7 GB of 31.4 and leaves the GPU
idle about two thirds of the time while it waits on data, so two jobs fit
comfortably and the second largely fills the first one's gaps — see
[docs/FIELD-NOTES.md](docs/FIELD-NOTES.md#2-concurrency).

### ActivityScan analysis

A chip has ~26,400 electrodes but records ~1,020 at once, so the Network file you
spike-sort covers about 4% of the array. The scan is the only view of the rest.

MaxWell stores on-chip threshold-crossing spikes with electrode positions in
plain, uncompressed HDF5, so this needs **no spike sorting, no GPU, and not even
the MaxWell HDF5 plugin**. A 6 GB, 6-well recording processes in about 8 seconds.

Produces per-electrode activity and amplitude maps, per-well QC verdicts,
network burst detection and synchrony, functional connectivity, selection-quality
scoring against the electrodes the Network recording kept, and per-group
comparisons. See [docs/ACTIVITY_SCAN.md](docs/ACTIVITY_SCAN.md).

### True completion status

A subprocess exit code cannot tell "every well failed" from "one well hit an OOM
and the rest are fine". `checkpoints.py` reads the pipeline's own per-well
checkpoint files and reports the real verdict:

```bash
python orchestration/checkpoints.py /path/to/AnalyzedData
```

```
6 well(s): 5 complete, 1 failed, 0 running  →  PARTIAL
  FAIL M07420/000016/well005  Sorting
       ↳ Sorting: torch.OutOfMemoryError: CUDA out of memory...
```

The UI shows the same per-well breakdown behind the **Wells** button.

### Longitudinal trends

```bash
python orchestration/activity_trends.py /path/to/scan_output
```

Aggregates scans across sessions into maturation curves per experimental group,
per-well trajectories, and per-timepoint comparisons. Scans are a better basis
for this than Network recordings, which use a different electrode selection each
session and so compare different samples of the array.

### AI report handoff

This tool does not write reports. When analysis finishes it prepares a
**handoff folder** for an AI assistant, which writes the report:

```
<output>/AI_HANDOFF/<timestamp>[_<batch>]/
    PROMPT.md        the request, with exact paths — the file you give the AI
    skills.md        what the data is, what every metric means, and the rules
    REQUIREMENTS.md  your requirements, from the UI's text box
    MANIFEST.json    every result file in scope, per well
    report/          where the AI writes the report
```

Type the study's requirements once in the **AI report** panel; they are saved
with the configuration and copied into every handoff. A handoff is prepared
automatically when a queued batch finishes (covering that batch's folders), or
on demand for all results. Then, on this server:

```bash
cd <output>/AI_HANDOFF/<timestamp> && claude "Read PROMPT.md and do what it says."
```

`orchestration/skills/skills.md` is the default skills file — edit it to change
what every future report does by default. Its rules (numbers only from files,
the well as the unit of replication, never write outside `report/`, the input
folder is read-only) are not overridden by requirements.

```bash
python orchestration/handoff.py /path/to/output --folder /input/260903 --requirements @req.md
```

### NWB (for DANDI)

With **Settings → Convert to NWB first** on (off by default), each Network
recording is converted to NWB, one file per well, under
`<output>/<project>/NWB/<project>/<date>/…`, and MEA-Analysis then analyses the
NWB files instead of the raw `.h5`. Results land where they always do. NWB files
are validated against the source, reused on re-analysis, and use standard gzip
compression so DANDI and any NWB reader can open them. One-time setup:
`./setup-nwb.sh`. Details, layout and limitations: [docs/NWB.md](docs/NWB.md).

### Dashboard and run history

Start at **Dashboard** and choose **MEA Orchestration** (the default) or
**Nextflow** (with KiloSort, when enabled). **Use both pipelines** runs
both on eligible dates. Only dates added by hand can use Nextflow. Watched
projects and the Master Sheet use MEA Orchestration. The **Progress** tab
keeps each pipeline’s controls and output folders separate. See
[Nextflow setup and checks](docs/NEXTFLOW.md) for the two supported towers.

**Axonal tracking** (when enabled) finds the axons in AxonTracking recordings,
only for dates someone picks. It has its own card on the Dashboard and its own
tab, and runs on all three cluster computers. See
[Axonal tracking](docs/AXONAL-TRACKING.md).

**A choice of spike sorter** (when enabled): dates added by hand can be sorted
with Kilosort, with Lupin, or with both to compare them side by side. Results go
to their own folders, one per sorter. See [Spike sorting](docs/SPIKE-SORTING.md).

The dashboard also shows what is running with
progress and a time-left estimate, what needs attention (failed runs, runs that
have gone quiet, machine problems), machine health (CPU, memory, GPU, disks,
analysis processes from `/proc`), and the full run history.

Every dispatch is recorded permanently in `work_dir/run_history.sqlite` — one
row per run, a timeline of every status/detail change, and a snapshot of the
settings it ran with — fed by `StateStore.on_update`, so the state file stays
"latest run per key" and nothing in the dispatch path changed. On first start
the existing state file is imported once. Each run has a detail page
(`#run/<id>`) with per-well outcomes and NWB conversion parsed from its log,
what it produced, and the exact command.

Endpoints: `GET /api/overview`, `/api/system`, `/api/history`
(`project`, `job`, `status`, `date`, `limit`, `offset`) and
`/api/history/{id}`. All read-only; system metrics come from a background
sampler, so a hung network mount or `nvidia-smi` never blocks a request.

### Reports for lab users (any AI on the server)

Lab members get reports by giving an AI that runs on the analysis computer
(Claude Code, or ChatGPT's Codex CLI) two things: the instructions file and the
output folder.

```
Instructions: <output folder>/AI_REPORT_INSTRUCTIONS.md — output folder: <output folder>.
Please make me a report on <project> for <dates>.
```

Every time watching starts or dates are queued, the server writes a small kit
into the current output folder:

```
AI_REPORT_INSTRUCTIONS.md   what the AI must do — contains no paths
report_tools/make_report    launcher: this machine's Python + orchestration/report/make_report.py
report_tools/skills.md      what every measurement means
```

Edit only the masters in `orchestration/skills/`. The AI runs, from the output
folder, `report_tools/make_report --project-dir <project> --list`, then
`--dates …` or `--all`. One date gives the standard two-tab report
(`orchestration/report/build_report.py`); several dates give it per date plus an
overview with trends. Reports go to `<project>/AI_HANDOFF/<stamp>_<label>/report/`
and appear in the UI's **AI report** tab.

### Queue

Folders can be queued explicitly rather than waiting for detection — select
them, and the AI handoff is prepared automatically when the batch completes.
Queued and detected dates of every project share one line per analysis type,
first come, first served; `/api/status` gives each waiting run its
`line_position`.
Already-analysed folders are reported as such before anything starts rather than
silently skipped.

### Output location matters more than anything else

The pipeline uses `--output-dir` as **scratch**, not just as a results
destination: it writes an uncompressed float32 copy of each recording there and
reads it back repeatedly. Measured on this dataset, one well of a 26 GB
recording produces an **81 GB** working file.

Put the output directory on a **local disk**. With it on a network mount, the
GPU sat at 0% while the machine pushed ~324 GB per well over CIFS, and heavy
folders took ~90 min/well instead of ~57.

If the output genuinely has to live on a network path, turn on **local staging**
(Configuration → Execution): the job runs against local scratch and the results
are copied back when the folder finishes. It declines rather than filling a
volume below `stage_min_free_gb`.

### Stopping

Two controls, because they do different things:

* **Stop scanning** — ends detection and dispatch. Jobs already running carry
  on. Right when changing settings mid-run.
* **Stop & cancel** — also ends jobs in flight, killing whole process groups.
  Finished wells keep their checkpoints, so this costs the well in progress and
  nothing else.

Never `pkill -f run_pipeline_driver` on its own: it leaves every per-well
subprocess running and orphaned, which is how two processes end up writing the
same output folder.

---

## Command line

Everything is usable without the UI:

```bash
# Watch and dispatch
python orchestration/watcher.py --watch-dir /data/incoming --output-dir /data/out

# One-shot dry run
python orchestration/watcher.py --watch-dir /data/incoming --once --dry-run

# Activity scan
python orchestration/activity_scan.py /data/240605 --output-dir /data/scan_out

# Per-well status
python orchestration/checkpoints.py /data/out
```

---

## Layout

```
setup.sh             one-time: virtualenv, dependencies, config
run.sh               start the UI
config.env           per-machine settings (not committed)
orchestration/
  watcher.py         completion detection, dispatch, queue, staging, watchdog
  api.py             FastAPI backend
  history.py         permanent run history (SQLite), fed by state updates
  rundetail.py       per-well outcomes, progress and outputs from a run's log
  monitor.py         CPU / memory / GPU / disks / processes sampler
  static/app.jsx     UI source (React/JSX)
  static/app.js      compiled UI — generated by `npm run build` in tests/
  static/index.html  page shell and styles
  static/vendor/     React, served locally (no CDN)
  driver_schema.py   mirror of the driver's CLI options
  mea_repo.py        locates MEA-Analysis, checks the contract
  checkpoints.py     per-well status from pipeline checkpoints
  activity_scan.py   whole-array ActivityScan analysis
  activity_trends.py cross-session aggregation
  handoff.py         prepares the AI report handoff folder
  first_look.py      builds MEA_Bench_Reports' first-look report after each handoff
  skills/skills.md   default skills file given to the AI with every handoff
  tabular.py         finds tables inside lab-notebook spreadsheets
  explore.py         those tables to figures and an HTML report
tests/
  build_ui.js        compiles app.jsx → app.js (`npm run build`)
  render_ui.js       renders app.js headlessly; fails if the page is blank
  click_ui.js        opens the Wells and Log panels and checks the same
  dashboard_ui.js    drives the Dashboard and a run page (history → run → Back)
  python/            stdlib unittest: history, log parsing, monitor, HTTP API
docs/
  FIELD-NOTES.md     performance findings, failure modes, debugging playbook
```

### Before changing the UI

Edit `orchestration/static/app.jsx`, never `app.js`. The browser loads the
compiled `app.js`; it used to download Babel (~3 MB) from a CDN and compile the
whole UI on every page load. Rebuild and test after every change:

```bash
cd tests && npm install && npm run build && npm test
```

`npm test` fails if `app.js` is stale. Backend tests (standard library only;
the API tests run against a *test* server and are skipped if none answers):

```bash
cd tests && MEA_TEST_URL=http://localhost:8766 ../.venv/bin/python -m unittest discover -s python
```
 A runtime error blanks the entire page
with nothing in the server log, and parsing is not enough — both failures so far
parsed perfectly.

## Requirements

`fastapi`, `uvicorn`, `h5py`, `numpy`, `matplotlib` — installed by `setup.sh`
into `.venv`. The watcher and checkpoint reader are standard library only.

**The Network analysis is not a dependency of this repo.** Spike sorting runs in
whatever environment `run_pipeline_driver.py` is launched with, so that checkout
needs its own working install (Kilosort4, SpikeInterface, CUDA torch, and the
MaxWell HDF5 plugin). If the pipeline lives in a different environment, set
`driver` and `python` in `.mea-watcher/job.json` to that environment's paths.

The activity scan needs neither a GPU nor the HDF5 plugin — it reads only
uncompressed spike data.

## Known limitations

* Sign-in has no password — it identifies people, it does not keep anyone out.
  Expose the port only on a trusted network, or reach it over an SSH tunnel.
* The analyzer stage (~37% of per-well time) runs on a single core, because no
  CLI flag reaches SpikeInterface's `n_jobs`. Fixing it needs a change in
  MEA-Analysis, which is deliberately not modified — see
  [docs/FIELD-NOTES.md](docs/FIELD-NOTES.md#6-known-measured-not-fixed).
* Delivery to OneDrive is discussed but not implemented.
* ActivityScan metrics are electrode-level, not sorted units; correlation and
  synchrony are computed within a recording block only, since electrodes in
  different blocks were never recorded simultaneously.
