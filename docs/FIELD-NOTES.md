# Field notes

What this system does on real hardware with real data, what went wrong, and why
each fix is the shape it is. Written after a week of running the IPN organoid
dataset end to end on `benshalom-labtower1`.

Read this before changing performance behaviour or the watcher's control flow.
Most of it was learned the expensive way, and several of the obvious changes are
obvious *and wrong* for reasons that are not visible in the code.

---

## 1. Where the time actually goes

> **Since 2026-10-05 spike sorting is off by default** (`--skip-spikesorting`):
> Phase 1, then threshold detection and burst analysis, with no Phase 2 GPU
> work and no Phase 3 analyzer. The figures below are for sorting **on**.
> In detection-only mode the pipeline leaves the checkpoint at stage 2
> (`PREPROCESSING_COMPLETE`) even when the well is finished, so
> `checkpoints.py` treats `processing_mode: spike_detection_only` + an existing
> `network_results.json` as complete. It also means `should_skip()` never fires
> for these wells: re-queuing a detection-only folder recomputes every well.

Measured across six wells of `260904`, output on a local disk:

| Phase | Share | Hardware | Notes |
|---|---|---|---|
| 1 — Preprocessing | ~16% (~9 min) | CPU + disk | Writes the float32 binary. Runs 16 workers. |
| 2 — Spike sorting | ~46% (~26 min) | GPU + disk | Kilosort4. Two full passes over the binary. |
| 3 — Analyzer | ~37% (~21 min) | **one CPU core** | Waveforms, quality metrics. See §6. |

About **56 minutes per well** on the heavy recordings. Short recordings
(`260818`, `260825`, `260828`) run at 1.7–3.5 min/well — the spread between
folders is recording *length*, not anything about the pipeline.

### The single most important fact

The pipeline writes an **uncompressed float32 copy of the whole recording** to
`<output-dir>/<...>/<well>/binary/`, and Kilosort reads it back two or more
times. Measured: a 26 GB `.h5` produced an **81 GB** binary for one well.

`--clean-up` deletes it afterwards, so it is pure scratch — but it is scratch
written to wherever `--output-dir` points.

**With the output directory on the NAS**, that meant ~324 GB crossing CIFS per
well. The GPU sampled at **0% utilisation for two solid minutes** while a job had
been "running" for three hours. The machine was not computing; it was waiting on
the network.

| | Output on NAS | Output on local disk |
|---|---|---|
| Heavy folder | ~90 min/well | ~57 min/well |
| 12 activity scans | 11 min | 4 min |
| Directory listing of the input mount, during a job | **2770 s** | 5–30 s |

That last row is the tell. The same `ls`-equivalent took 8 seconds when idle and
46 minutes while a sorting job ran. If you ever see scan times explode, look for
something writing bulk data to the same mount.

**Current setting:** output is on `/mnt/Vol20tb2/hitesh_mea_analysis/mea_outputs`.
Raw data is still read from the NAS — that is one sequential read of a compressed
file per well, roughly 9 minutes, and moving it would buy little.

### Local staging (`stage_locally`)

If the output directory ever has to be a network path again, `stage_locally`
runs the job against local scratch and copies results back afterwards. It is
**off by default** and only worth turning on in that situation — with output
already local it adds a pointless copy.

It estimates the working set as **3.5 × the largest recording in the run**,
measured against the *whole* `.h5`, not one well's share of it. The first
version divided by the well count and underestimated by six times (13 GB
predicted against 81 GB actual). The `.h5` is compressed; its size on disk tells
you very little about the uncompressed working set.

That figure is for one well at a time, which holds only with **"Delete each
well's working files as soon as it finishes"** (`clean_up`) on. With it off,
every well's binary stays until the date ends. The estimate is then **14 × all
the run's recordings together** (11.4–12.7 measured). Before 2026-10-21 the
estimate assumed clean-up either way, and 261003 (472 GB of recordings, about
6.5 TB of binaries) filled a 3.6 TB SSD. The settings page now shows the
clean-up switch right below the fast-disk switch.

It declines rather than fills a disk: if staging would take the volume below
`stage_min_free_gb` (200 by default), it logs why and runs against the output
directory as normal. The floor is also watched while the job runs. A staged job
is stopped once the scratch disk drops below it (20 GB at the least), with a
plain reason, so the remaining wells do not each fail in turn with "No space
left on device".

---

## 2. Concurrency

`max_concurrent_network` was 1, with a comment saying two Kilosort jobs would
exhaust a single GPU. Measured on the RTX 5090 during the sorting phase:

* **peak VRAM 7.7 GB** of 31.4 — about a quarter of the card
* **mean utilisation 37%**, oscillating `1% → 100% → 1%` as it waits for data

So two jobs fit on memory, and the second mostly fills the first one's idle
gaps. Better still, one job's CPU-only Phase 3 overlaps another's GPU Phase 2.

**Currently set to 2.** Three may also fit (23 GB, ~110% utilisation) but has
not been tried. If you raise it, watch `free -g`: each job's preprocessing runs
16 workers, and RAM is the resource with the least headroom data behind it.

Do not restore the old "raise only with multiple GPUs" advice. It was written
before anything was measured and it is wrong for this card.

---

## 3. Failure modes seen in production

### Stale `sorter_output` — cost 13 of 48 wells

`mea_sorting.py` calls `si.run_sorter(..., remove_existing_folder=True)`, so
SpikeInterface runs `shutil.rmtree(sorter_output)` **with no error handling**. On
this network mount that raises:

```
OSError: [Errno 39] Directory not empty: 'sorter_output'
```

and the well exits 1. The pipeline resumes from its checkpoint and reaches the
same line within ~30 seconds on every retry, so a well that hits this fails
identically forever.

Confirmed, not inferred: `--clean-up` survives the same operation on the same
mount only because it passes `ignore_errors=True`, and the leftover empty
`binary/` directories prove `rmtree` is emptying directories it then cannot
remove.

**Fix:** `clear_stale_sorter_output()` renames the folder aside before dispatch
and deletes the renamed copy best-effort. A rename does not require the directory
to be empty, so it works whatever is holding those entries. Only wells whose
checkpoint is **below `SORTING_COMPLETE` (stage 4)** are touched — at or above
it the pipeline reads `sorter_output` back to resume.

### Orphaned processes — caused the above, repeatedly

`pkill -f run_pipeline_driver` kills the driver and **leaves every per-well
subprocess running**, reparented to init. They keep writing to the output tree,
and a fresh server then queues the same folders — two processes creating and
deleting the same `sorter_output`.

To stop everything by hand:

```bash
pkill -f run_pipeline_driver && sleep 2 && pkill -f mea_analysis_routine
```

Better: use **Stop & cancel** in the UI, which kills process groups properly.

The server now warns at startup about any pipeline process it did not start,
with a ready-made `kill` command. It reports, never kills — a long sort is
expensive to discard, and a matching process might be someone else's.

### Two watchers in one process

Saving configuration replaced `_watcher` without stopping the old one, and
`get_watcher()` was an unguarded `if None: create` while FastAPI serves requests
from a thread pool. Two watchers meant two scan loops and two `StateStore`
instances writing the same file: entries clobbered each other (runs vanished from
the UI) and `watcher_state.tmp` raced into `FileNotFoundError`.

Both closed. `_flush()` also writes to a per-process, per-thread temp name now,
so concurrent writers cannot delete each other's file mid-rename.

### Scan storms

`/api/status` is polled every 2 s and called `candidate_runs()`, which `rglob`'d
every recording folder — twice per folder, once per enabled job. On this NAS that
is a full recursive walk of the dataset every two seconds. The endpoint took
longer to answer than the poll interval, the thread pool filled with overlapping
walks, and the UI stopped updating entirely.

Three changes: `/api/status` never walks (serves the scan loop's cache, returns
`None` while a first scan runs); `jobs_for()` walks once and partitions by assay
instead of once per job; and **folders whose work is already claimed are never
deep-read again**. Steady state is now `0 of 12 folder(s) needed a full read`.

A fourth change was a mistake worth recording: an adaptive back-off that slept as
long as the last scan took. On a contended mount that measured contention and
scheduled another equally long walk — a feedback loop. It is capped at
`max_poll_seconds` now, and the real fix was not walking at all.

### The watchdog killing healthy jobs

Two separate errors here, both mine.

`stall_minutes` was 45. During the scan storms, jobs starved of I/O went quiet
for longer than that and were killed as stuck. Now **120 minutes**, and the
message no longer asserts the GPU is at fault — it lists both possibilities and
points at the log.

`max_runtime_hours` was 12. An 18-well folder at ~57 min/well is a 17-hour job
working perfectly; five were destroyed by this. **Now 0 — disabled.** Whether a
job is stuck is answered by it going quiet, which is evidence. Elapsed time is
evidence only that the work is large.

### NVIDIA driver/library mismatch

`nvidia-smi` reporting `Driver/library version mismatch` after a driver upgrade
does not make CUDA fail cleanly — **it makes CUDA calls block**. Kilosort hangs,
holds the GPU slot, and nothing in any log explains it. `rmmod` fails while the
desktop session holds `nvidia_drm`, so this needs a reboot.

`check_gpu()` now probes before a Network job takes the slot, with its own 90 s
deadline, and fails the job with a readable message instead of hanging.
`GET /api/gpu` gives the same answer on demand.

### The first full run on the SSD (2026-10-20/21)

All 26 IPN and B6J dates, detection only, scratch on `/mnt/STUART_SSD_SCRATCH`,
two Network jobs at once. Four things went wrong. All are fixed.

* **The SSD filled** (3.6 TB): clean-up was off and the space estimate assumed
  it was on (see Local staging). 261003, 260901 and 260907 lost 27 of 66,
  18 of 34 and 8 of 14 wells, nearly all to "No space left on device".
* **Five dates were killed whole** by systemd-oomd (see the memory ceiling in
  §6) and showed "failed" with no reason. A job that ends with a non-zero code
  now always says why, in words: "stopped by the system (killed)…".
* **Well counts were inflated.** With the disk full, one of the driver's log
  handlers failed and Python printed every message twice (once quoting the
  source line), so 261003 read "77 of 116 failed". Counts are now of distinct
  wells. Wells missing from their recording ("stream_id wellNNN is not in
  [...]") are counted apart, not as failures.
* **Saving the settings page reset the job.json-only settings**
  (`memory_limit_gb`, `stall_minutes`, `max_runtime_hours`,
  `kill_grace_seconds`, `max_poll_seconds`) to their defaults. A save now keeps
  them.

### Restarts recorded running work as failed (2026-12-10)

A deploy restart (`systemctl --user restart mea-bench`, KillMode=control-group)
sends SIGTERM to the bench and to every child at the same moment. The job
threads saw their children die before the bench knew it was stopping. Two
activity scans were recorded "failed (signal 15)" and stayed so, a first-look
build was recorded failed, and a standard report was lost with its export half
made. uvicorn then waited for open page requests with no limit, and for that
minute the bench went on starting new dates, until systemd killed it all.

Now (`orchestration/lifecycle.py`): the signal handler marks the shutdown before
anything else, nothing new starts, and each job ends its own process tree and
leaves its record in flight. A child that fails while the bench is stopping
(signal or exit code, e.g. 143) counts as cut short. The next start carries
everything on: runs in their original batch, which still gets its report;
standard reports from `<work>/pending_reports.json` (only the projects not
made yet); first-look builds from their saved queue. A stop takes well under a
second. Exports carry `.incomplete` until finished; one whose maker died is
moved to `AI_HANDOFF/older/`. Staged results are marked `<date>.copy-back-pending`
from staging until copied back, so a crash leaves them to be copied at the
date's next run. KillMode=mixed would not do: the unit's main process is `sg`,
which does not pass SIGTERM on to the bench. Tests: `tests/python/test_shutdown.py`.

### Jobs carried other projects' results for the same date (2026-12-11)

JGA_CSB1_112024_VD 241218 failed before it reached the cluster: "could not
prepare the job's shared folder ... rsync ... some files vanished (code 24)".
The bench copies a date's earlier results into the job's shared folder, and it
found them by matching `<output>/*/<date>`. Dates repeat across projects (334
of the Master Sheet's finished dates share theirs), so that also matched
CDKL5-R59X_WT_GentleMacs's 241218, which was being written at that moment. The
worse half: a job, or a staged run, copied every folder it carried back at the
end, so another project's folder went back as it was when the job started,
over anything that project's own job had written meanwhile (the test shows a
rewritten file put back to its old content). The run history shows two such
overlaps (Human_Primary_Neurons_Healthy 240301 and 240305 over
Folic_Acid_Organoids_T1's); their wells are all complete, with no sign of
anything put back.

Now a date's results are only the folders the pipeline writes for that run
folder: `<output>/<a>/<b>` for each Network recording, `<a>/<b>` being the two
folders above the chip (`<project>/<date>` in the usual layout), as
`mea_infra.py` builds them. Checked on every finished Master Sheet date: each
gets exactly its own folder. The same overwrite could still happen within one
project: one with its recordings on two disks runs each date twice, into one
folder, and both runs take the earlier results along. Copying back now keeps a
file that is newer where it goes (rsync `--update`, and the same in the plain
copy), and the cluster copy check accepts it. rbs_maxtwo_desktop 240301 failed
on that check ("29 result file(s) did not arrive"): they were
Folic_Acid_Organoids_T1's. Tests: `test_slurm.py`
(`test_only_this_projects_results_go_with_the_job`,
`test_a_file_rewritten_here_during_the_job_is_kept`,
`test_a_newer_file_here_is_kept_by_either_copy`).

---

## 4. Things that look like bugs and are not

**GPU at 0%.** Normal during Phase 1 and Phase 3. Only Phase 2 uses the GPU.
Sample over a minute and check which phase the log is in before concluding
anything.

**Seventeen identical `mea_analysis_routine.py` processes.** One well plus its
16 preprocessing workers. `n_jobs=16` is hardcoded in `mea_preprocessing.py`.

**Silence in the orchestration log for hours.** It only logs job start and
finish. Per-well progress is in the driver log and the checkpoints.

**`ValueError: n_samples=2 should be >= n_clusters=6`.** A well with essentially
no spikes. Real biology, not a fault. Expect roughly 1 in 20.

**A run marked Complete with "N of M well subprocess(es) failed".** Correct: the
job finished, and some wells failed. The row note is coloured when it says
`failed`.

**`ps %cpu`** is a lifetime average, not an instantaneous reading. A process at
28% has used 28% of one core *since it started*.

---

## 5. Debugging playbook

```bash
# Is anything actually running, and is it ours?
ps -eo pid,ppid,etime,cmd | grep -E "run_pipeline_driver|mea_analysis_routine" | grep -v grep

# What does the server think is happening?
curl -s localhost:8000/api/status | python3 -c "import sys,json;d=json.load(sys.stdin);\
print('running:',d['running']);[print('%-8s %-13s %-9s %s'%(r['run'],r['job_label'],r['status'],\
r.get('error') or r.get('detail') or '')) for r in d['runs']]"

# Per-well truth for one folder (path= the INPUT folder)
curl -s "localhost:8000/api/runs/checkpoints?path=/path/to/input/260904" \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['summary'])"

# Can spike sorting run at all?
curl -s "localhost:8000/api/gpu?refresh=true"

# Which phase is the current well in?
ls -t <output>/orchestration_logs/*_network_*.log | head -1 | xargs tail -n 20

# Phase timings across a whole folder
ls -t <output>/orchestration_logs/260904_network_*.log | head -1 \
  | xargs grep -E "Phase 1|Phase 2\]|Phase 3|Sorting finished"

# Is the GPU busy, over time rather than one sample?
for i in $(seq 1 24); do nvidia-smi --query-gpu=memory.used,utilization.gpu \
  --format=csv,noheader; sleep 5; done

# How big is the working set right now?
find <output> -type d -name binary -exec du -sh {} \;
```

### Re-running selectively

Two layers decide what happens:

1. **The state file** decides whether a folder is dispatched at all.
   `CLAIMED = {detected, dispatched, running, done, failed}` — a claimed folder
   is skipped entirely. Note **`failed` is claimed**, so a failed job never
   re-runs on its own; clear it first (per-row ↻, or
   `POST /api/runs/reset-all {"which":"failed"}`).
   `interrupted` is *not* claimed, so jobs cut short by a restart resume
   automatically.

2. **The pipeline's checkpoints**, which live inside the output folder, decide
   which wells actually compute. `should_skip()` returns true at
   `REPORTS_COMPLETE`, so finished wells exit in seconds.

So re-queuing a folder costs a driver launch plus a few seconds per finished
well. Deleting the output folder discards the checkpoints and genuinely re-runs
everything.

---

## 6. Known, measured, not fixed

### The analyzer runs on one core of thirty-two

Phase 3 is ~37% of per-well time and is single-threaded. `mea_analyzer.py`
already has the plumbing:

```python
compute_kwargs = {'verbose': self.verbose}
if self.n_jobs is not None:
    compute_kwargs['n_jobs'] = int(self.n_jobs)
```

But `n_jobs` is only a Python-level argument of `MEARunOptions` — **no CLI flag
sets it**, so it is always `None` and SpikeInterface's default of 1 applies. By
contrast `mea_preprocessing.py` hardcodes a fallback of 16, which is why Phase 1
is the fast phase.

Fixing it needs about six lines in MEA-Analysis (`--n-jobs` in two argparse
blocks, pass-through in `MEARunOptions`, three entries in `config_loader.py`).
**That repo is deliberately not modified**, so this is left alone. There is no
external route: `set_global_job_kwargs()` is per-process and not persisted.

Estimated gain if it were done: Phase 3 from ~21 to ~5 min, so ~56 → ~40 min per
well.

### One noisy well can use all the RAM — now capped

On 2026-10-07 the server died of an out-of-memory failure. In 260903, well
`M07301/000097/well000` detected 725 million spikes, and loading them for
network-burst analysis used all 63 GB while 261003 ran beside it. The service
was started with `OOMPolicy=stop`, so the kernel killing one process stopped
the server and both jobs.

Two things now stand in the way:

* Start the server with **`OOMPolicy=continue`**
  (`systemd-run --user --unit=mea-ui -p OOMPolicy=continue ./run.sh`), so a
  killed process is only that process.
* Each Network job runs under a **memory ceiling** (`memguard.py`). The spike
  count is only known inside the per-well routine, which is not ours to change,
  so the limit is applied from outside: the driver is started in its own
  systemd scope with `MemoryMax`. At the ceiling the kernel ends the largest
  process in that scope, which is the well using the memory. The driver logs
  `Exit Code: -9` for it and moves to the next well. The job ends "done" with a
  note saying how many wells were stopped.

`memory_limit_gb` in `job.json` sets it: `0` (default) is automatic — RAM minus
8 GB, shared between the Network jobs allowed at once, so 27.5 GB each here with
two at a time. A positive number is used as given; a negative one turns it off.
Measured on 2026-10-12 over three real dates: the whole job peaked at 9 to 18 GB,
and the largest single well process at 18 GB (260919). The scope is bound to the
server's service, so stopping the server still stops its jobs. Without
`systemd-run --user` the job runs with no ceiling and a warning is logged once.

**Restart is the exception.** Tested 2026-10-14: stopping the service, or the
service crashing and being restarted by `Restart=on-failure`, ends the job's
scope — but a deliberate `systemctl --user restart` does not (`BindsTo` and
`PartOf` were both tried). The job kept running unseen while the new server
marked it "interrupted", and resuming it would have started a second copy
writing into the same wells. So the server, when it starts, stops any scope
bound to its own service (`memguard.stop_orphans`) and logs "Stopped N analysis
job(s) left running by the previous server". Scopes of other servers and other
users are never touched. Since 2026-12-11 the server also ends its own jobs, scope
or not, before it exits (see "Restarts recorded running work as failed"); this
check remains for a server that was killed outright.

The ceiling counts the file cache the job fills as well as its own memory. The
kernel gives cache back before it kills anything, but **systemd-oomd does not
wait for that**. Ubuntu turns it on for every user's service manager
(`ManagedOOMMemoryPressure=kill`, 50% for 20 s, from
`/usr/lib/systemd/system/user@.service.d/10-oomd-user-service-defaults.conf`).
A job at its ceiling is mostly cache, from the working file of up to ~145 GB
it writes for each well, and is reclaimed constantly. oomd reads that as
pressure and kills the whole scope: every well of the date, exit code -9,
nothing in the log. On 2026-10-21 five dates died this way, all while writing
that file, with under 2 GB of real memory in use. `oomctl dump` lists the
accounts it watches. The fix takes root and covers one account only (here
s-user-b, uid 1011):

    sudo mkdir -p /etc/systemd/system/user@1011.service.d
    printf '[Service]\nManagedOOMMemoryPressure=auto\n' | \
        sudo tee /etc/systemd/system/user@1011.service.d/90-mea-no-oomd-pressure.conf
    sudo systemctl daemon-reload

The ceiling still protects the machine. While oomd is set to kill for the
server's account, the server logs a warning, System health shows one, and a
job killed that way says so.

### Other open items

* **OneDrive delivery** — discussed, not built. The architectural point: push
  finished reports with `rclone` after generation rather than mounting OneDrive
  and writing into it. A hung FUSE mount blocks every process that touches the
  path. Institutional tenants usually need admin consent for the app
  registration, which is the real blocker.
* **`/mnt/Vol20tb1` is full** (146 GB free of 19 TB on 2026-10-21). Not used for anything
  here any more, but worth knowing.

---

## 7. Constraints that must hold

* **MEA-Analysis is never modified.** Everything here works around it: the
  `python3` shim, clearing `sorter_output`, local staging. That is the cost of
  the independence, and it is deliberate.
* **The input directory is read-only.** The watcher never writes into the folder
  it watches.
* **Sign-in names people; it does not keep them out.** Name and email, no
  password: a session cookie, `users.sqlite` (users, sessions, who-did-what)
  and the person's name on every run (state entry and `run_history.sqlite`).
  Bound to 127.0.0.1 by default (the SSH tunnel is the security boundary); the
  lab's shared page sets `UI_HOST=0.0.0.0`, where the trusted network is. Every
  `/api/` call needs a session except signing in and `GET /api/status` from the
  server itself, which `report/make_report.py` uses.
* **Queueing is one decision at a time.** Checking whether a folder is free
  and marking it started happen under one lock (`Watcher._queue_lock`), so two
  people queueing the same date at once — or a person and the scan loop — start
  it once. A date counts as already analysed while the results folder its last
  finished run wrote still exists; deleted results mean "not analysed".
* **This tool does not write reports.** It prepares an AI handoff folder
  (`handoff.py`, `skills/skills.md`) under the *output* directory. The rules in
  `skills.md` — every number from a file, the well as the unit of replication,
  write only into the handoff's `report/` — are what keep the AI honest, so
  change them deliberately. Config validation refuses any output, checkpoint,
  scratch or work directory inside the input folder, before creating anything.

---

## 8. Testing the UI

The UI source is `orchestration/static/app.jsx`; the browser loads the compiled
`app.js` and a local copy of React. A runtime error anywhere in it blanks the
whole page, with nothing in the server log — this happened twice, and both times
the JSX parsed perfectly.

```bash
cd tests
npm install        # jsdom, react, react-dom, @babel/standalone
npm run build      # app.jsx -> app.js; commit both
npm test           # fails if app.js is stale
```

**Why compiled.** The page used to pull React and `@babel/standalone` (~3 MB)
from unpkg and compile ~1,700 lines of JSX in the browser on every load — the
single largest cost of opening the UI over a tunnel. Alongside that: the status
poll no longer overlaps itself or runs while the tab is hidden, per-well
checkpoints refresh every 10 s instead of 2 s, responses are gzipped, the folder
picker uses one depth-limited cached listing per folder instead of up to four
unbounded `rglob`s, and Preview no longer walks the whole input tree (nor marks
running jobs interrupted, which its throwaway `Watcher` used to do).

`render_ui.js` renders the page under jsdom with `fetch` stubbed, in the stopped
and running states, and fails if it comes out blank. `click_ui.js` opens the
Wells and Log panels, which is where the second failure was: `RunBlock` rendered
`<Wells>` and no such component existed.

`dashboard_ui.js` drives the Dashboard and a run page with full fake data:
attention items, a running card with progress, system health with a GPU fault,
opening a run from the history, every section of the run page, Back, the
Progress tab's **Details** button and an unknown run id.

`tests/python/` holds stdlib `unittest` suites for the run history (lifecycle,
re-dispatch, restarts, two history objects on one file — a settings save
replaces the watcher while the old one keeps finishing its jobs), log parsing on
fixtures copied from real raw and NWB logs, the monitor parsers, and the HTTP
API against a test server. No pytest: nothing extra may be installed into the
live environment.

**Run this after any change to `index.html`.** Parsing is not enough.

Two specific traps in that file:

* `App` has early returns. **Every hook must sit above them.** A `useEffect`
  added below them ran on later renders but not the first, which is
  "rendered more hooks than during the previous render" and unmounts everything.
* The configuration panel only renders when the watcher is **stopped**, and the
  control that reveals it is itself hidden while running.
