#!/usr/bin/env python3
"""
MEA recording watcher — detects when a run folder (e.g. ``000041``) has been
**completely dumped** to the watched directory, then triggers
``run_pipeline_driver.py`` on it with options supplied by the UI.

Design constraints
------------------
* **Read-only on the data server.** The watcher only *reads* run folders
  (file sizes, mtimes, and the MaxWell ``mxassay.metadata`` marker). It never
  writes anything into the watched directory.
* **The analysis repo is never modified.** The pipeline is invoked as a normal
  subprocess exactly as a human would run it from the command line.
* **All options come from the UI.** Input path, output path, and every
  ``run_pipeline_driver.py`` flag are supplied as a job config (see
  ``driver_schema.py``), so the UI is the single control surface.

Completion detection
--------------------
A run folder is dispatched only when all of these hold:

1. It contains a recording file (``data.raw.h5`` by default).
2. MaxWell wrote a ``finished=`` marker into ``mxassay.metadata``
   (optional — disable with ``require_finished_marker: false``).
3. **Quiescence:** nothing anywhere under the folder changed in size, mtime, or
   file count across two consecutive checks separated by ``settle_seconds``.
   This is what guarantees a multi-GB ``data.raw.h5`` has finished copying.

Detection is *stateless across polls*: the fingerprint from the previous scan is
remembered, so the watcher does not block while waiting for a folder to settle
and can supervise many runs concurrently.

Usage
-----
    # Driven by a job config written by the UI
    python orchestration/watcher.py --job-config /var/lib/mea-watcher/job.json

    # Ad-hoc from the command line
    python orchestration/watcher.py --watch-dir /mnt/server2/incoming \
        --output-dir /data/AnalyzedData --once --dry-run
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import uuid
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkpoints  # noqa: E402
import slurm_backend  # noqa: E402
import nextflow_lane  # noqa: E402
import axon_lane  # noqa: E402
import custom_lane  # noqa: E402
import sorter_lane  # noqa: E402
import recipes  # noqa: E402
import memguard  # noqa: E402
import lifecycle  # noqa: E402
from driver_schema import build_driver_args, default_options  # noqa: E402
from mea_repo import find_mea_repo, find_driver_python, check_python, required_imports  # noqa: E402

LOG = logging.getLogger("mea.watcher")

# A well the driver reports as failed, with its recording when given. Also
# matches the "Message: '...'" copy Python prints when logging itself fails,
# but not the quoted source line, which reads "{stream_id}".
WELL_FAILED = re.compile(r"Subprocess failed for (well\d+)(?: in ([^\s']+))?")
WELL_NOT_IN_RECORDING = re.compile(r"stream_id (well\d+) is not in")
WELL_CONV_FAILED = re.compile(r"NWB conversion failed for (\S+?)(?: in (\S+))?: ")
WELL_LAUNCH = re.compile(r"mea_analysis_routine\.py '([^']+)'.*--well (well\d+)")
# What well_gate.py says about a well it did not start.
WELL_GATED = re.compile(r"MEA-BENCH (well\d+): (already analysed|empty recording)")
# The same two cases in logs from before the gate: a finished well the
# pipeline could not resume, and a recording with no samples.
WELL_RESUME_CRASH = "'si_file' referenced before assignment"
WELL_EMPTY_CRASH = "file.seek(file_size_bytes - 1)"

# This repo (Orchestration-MEA), not the analysis repo.
REPO_ROOT = Path(__file__).resolve().parent.parent
ACTIVITY_SCRIPT = Path(__file__).resolve().parent / "activity_scan.py"
WELL_GATE = Path(__file__).resolve().parent / "well_gate.py"
# What a lab member points their AI at to get a report. Written into the
# output folder (whichever it is at the time) by place_report_instructions().
REPORT_INSTRUCTIONS = Path(__file__).resolve().parent / "skills" / "AI_REPORT_INSTRUCTIONS.md"

# The MEA-Analysis checkout is external and located at runtime — see mea_repo.py.
def _default_driver() -> str:
    """Absolute path to the driver, or "" when the repo cannot be found.

    Never a bare relative path: that silently becomes CWD-dependent and fails
    in a way that looks like a missing file rather than a missing repo.
    """
    found = find_mea_repo()
    return str(found / "run_pipeline_driver.py") if found else ""


DEFAULT_DRIVER = _default_driver()

# The two independent analyses, and Varda's Nextflow pipeline on the Network
# recordings: a second lane, only for dates someone picks (nextflow_lane.py).
JOB_NETWORK = "network"
JOB_ACTIVITY = "activity"
JOB_NEXTFLOW = "nextflow"
# A custom pipeline: steps of both pipelines, as a saved recipe says (recipes.py).
JOB_CUSTOM = "custom"
# Axonal tracking of AxonTracking recordings, only for dates someone picks (axon_lane.py).
JOB_AXON = "axon"
# Spike sorting with a chosen sorter, only for dates someone picks (sorter_lane.py).
JOB_KILOSORT = "kilosort"
JOB_LUPIN = "lupin"
SORTERS = (JOB_KILOSORT, JOB_LUPIN)
JOB_LABELS = {JOB_NETWORK: "Network", JOB_ACTIVITY: "Activity scan", JOB_NEXTFLOW: "Nextflow",
              JOB_CUSTOM: "Custom pipeline", JOB_AXON: "Axonal tracking",
              JOB_KILOSORT: "Kilosort", JOB_LUPIN: "Lupin"}
# Which analyses a date picked by hand gets: the Bench's own, Varda's, both,
# a custom pipeline, axonal tracking, or spike sorting with one sorter or both.
LANES = {"standard": (JOB_NETWORK, JOB_ACTIVITY), "nextflow": (JOB_NEXTFLOW,),
         "both": (JOB_NETWORK, JOB_ACTIVITY, JOB_NEXTFLOW), "custom": (JOB_CUSTOM,),
         "axon": (JOB_AXON,), "kilosort": (JOB_KILOSORT,), "lupin": (JOB_LUPIN,), "sorters": SORTERS}
# Lanes whose dates go to the cluster one well per job.
WELL_JOBS = (JOB_NEXTFLOW, JOB_CUSTOM, JOB_AXON, *SORTERS)
# State/logs live outside the watched (read-only) data server and outside the repo.
DEFAULT_WORK_DIR = Path(os.environ.get("MEA_WATCHER_HOME", Path.home() / ".mea-watcher"))


# --------------------------------------------------------------------------- #
# Job configuration (produced by the UI)
# --------------------------------------------------------------------------- #
@dataclass
class JobConfig:
    """Everything the UI supplies for a watch job."""

    # The project folders being watched, each {"path", "added_by",
    # "added_by_email", "added_at", "paused"}. Several projects record in the
    # same month and different people look after them, so one server watches
    # them all, with one queue, and each date is credited to the person who
    # added its project. All of them are input: only ever read.
    watch_dirs: list = field(default_factory=list)
    # One folder to watch, for the command line and configs saved before the
    # list existed. Moved into watch_dirs when the config is built.
    watch_dir: str = ""
    driver_options: dict = field(default_factory=default_options)  # all driver flags

    # --- Analyses -----------------------------------------------------------
    # The two analyses are independent jobs: they are enabled separately, run as
    # separate processes, write to separate outputs, and are tracked separately.
    #
    # 1. Network  — run_pipeline_driver.py (spike sorting; needs a GPU)
    # 2. Activity — activity_scan.py (whole-array maps; CPU only, seconds)
    run_network: bool = True
    run_activity: bool = False

    # Detection tuning
    h5_glob: str = "data.raw.h5"
    # Only recordings under this path component are processed, matching the
    # driver's own filter. "Network" excludes ActivityScan. Blank = no filter.
    assay_subfolder: str = "Network"
    # Assay folder holding the activity scans.
    activity_subfolder: str = "ActivityScan"
    # Where activity-scan results go. Blank -> <output_dir>/ActivityScan.
    activity_output_dir: str = ""
    activity_active_hz: float = 0.05
    activity_figures: bool = True

    # --- Concurrency --------------------------------------------------------
    # Kilosort4 holds many GB of VRAM, so two Network jobs on one GPU will
    # OOM. Jobs beyond the limit queue instead of running; they are shown as
    # "Queued" in the UI. Activity scans are CPU-only and cheap, so they get a
    # separate, larger limit and never wait behind spike sorting.
    max_concurrent_network: int = 1
    max_concurrent_activity: int = 2
    # --- Where Network analyses run ----------------------------------------
    # "local": on this machine, one GPU slot at a time (max_concurrent_network).
    # "slurm": each date is one job in the lab's Slurm queue, on whichever of
    # the cluster's computers is free; see slurm_backend.py. Activity scans
    # always run here: they are CPU-only and take seconds.
    executor: str = "local"
    slurm_client: str = slurm_backend.DEFAULT_CLIENT
    # Each cluster computer: {"node", "python", "mea_repo", "nas"}, its own
    # paths, since they differ between computers.
    slurm_nodes: list = field(default_factory=list)
    # Where the NAS is mounted on this machine. A date must be inside it for
    # a cluster computer to find it under its own mount.
    slurm_nas_here: str = ""
    slurm_cpus: int = 8
    slurm_mem_gb: int = 32
    slurm_hours: float = 24.0
    # Dates handed to the cluster at once. The rest wait in this server's own
    # first-come line, where they can still be held or reordered.
    slurm_max_jobs: int = 3
    # Spike sorting needs a GPU; pin it to one computer (the one with the
    # most graphics memory), or leave blank for any.
    slurm_gpu_node: str = ""
    slurm_results_dir: str = "/mnt/mea-cluster/results/mea-bench"
    slurm_scratch_dir: str = "/mnt/mea-scratch/mea-bench"
    slurm_hdf5_plugin_path: str = "/usr/local/hdf5/lib/plugin"
    slurm_poll_seconds: int = 10
    # --- Varda's Nextflow pipeline (nextflow_lane.py) ------------------------
    # Offered only for dates someone picks, never for watched projects or the
    # Master Sheet, and only on the cluster. Results go to their own folder,
    # next to output_dir, never into it.
    nextflow_enabled: bool = False
    nextflow_root: str = "/mnt/mea-cluster/nextflow"
    nextflow_output_dir: str = "/mnt/MaxwellData_Backup/MEA_Analysis_Nextflow"
    nextflow_cpus: int = 16
    nextflow_mem_gb: int = 32
    nextflow_hours: float = 24.0
    # Nextflow jobs at once: each holds a GPU computer for hours.
    nextflow_max_jobs: int = 2
    # The computers Nextflow jobs may use, one well on each at a time.
    # Never submit without a tower reservation. The two towers only (the user, 2026-12-13): with the
    # same settings their Kilosort4 sorts agree at a median 0.993 per unit,
    # BenShalomLabServer's with either at 0.957 (it differs from the first
    # clustering on; cause not found yet). The cluster client can name one
    # computer but not leave one out, so the Bench picks one for each well.
    nextflow_nodes: list = field(default_factory=lambda: list(nextflow_lane.TOWERS))
    # Kilosort4 waits for this much free GPU memory (labtower1's GPU is shared
    # with work outside Slurm), at most nextflow_gpu_wait_minutes. An idle
    # 12 GB card shows a little under 12 free.
    nextflow_gpu_free_gb: int = 10
    nextflow_gpu_wait_minutes: int = 120
    # The stages' scientific settings (main_stages.nf), as in Varda's
    # README_LOCAL.md example run; to be confirmed with her.
    nextflow_stage_args: list = field(default_factory=lambda: [
        "--preprocessing_args=--motion skip --denoising cmr", "--torch_device", "cuda"])
    # Kilosort4's settings (in the pipeline checkout), passed as --params_file,
    # with batch_size replaced, the same on every computer. Varda's 60000 does
    # did not fit the KCNT1 test on a 12 GB card. On that well 25000 agreed with
    # it at a median 0.92 per unit (same well, 2026-12-11/12). At 25000 the
    # 5090 and labtower2's 3060 agree at 0.993 (2026-12-13). Some wells still
    # exhaust the 3060. Do not silently alter sorting parameters on retry.
    nextflow_ks4_params: str = "scripts/params_no_motion.json"
    nextflow_ks4_batch_size: int = 25000
    # A text file of the only wells to sort, one unit id a line (blank lines
    # and anything after a # are skipped); empty sorts every well. Read as
    # each date starts, so the list can change without a restart. A list that
    # cannot be read stops the date: it never means every well.
    nextflow_only_units: str = ""
    # --- Custom pipelines (recipes.py, custom_lane.py) ----------------------
    # Steps of both pipelines in one run, as a saved recipe says. Like
    # Nextflow: only for dates someone picks, on the cluster, one well per
    # job on the computers in nextflow_nodes, results in their own folder.
    custom_enabled: bool = False
    custom_output_dir: str = "/mnt/MaxwellData_Backup/MEA_Analysis_Custom"
    # Nextflow can take MEA Orchestration's results once Varda's pipeline has
    # an import step; until then a standard step is never followed by a
    # Nextflow one.
    nextflow_import_ready: bool = False
    # --- Axonal tracking (axon_lane.py) -------------------------------------
    # AxonTracking recordings only, and only dates someone picks: one cluster
    # job per well, on any computer of the cluster, results in their own
    # folder. The software is in axon_root, which every computer reads.
    axon_enabled: bool = False
    axon_root: str = "/mnt/mea-cluster/axon"
    axon_output_dir: str = "/mnt/Vol20tb2/MEA_Analysis_Axons"
    axon_subfolder: str = "AxonTracking"
    # The computers it may use, one well on each at a time. Empty: every one configured.
    axon_nodes: list = field(default_factory=list)
    axon_max_jobs: int = 3
    axon_cpus: int = 10
    axon_mem_gb: int = 32
    axon_hours: float = 12.0
    # With less graphics memory free than this, a well is sorted on the processor.
    axon_gpu_free_gb: int = 10
    # --- Spike sorting with a chosen sorter (sorter_lane.py) ----------------
    # Kilosort, Lupin or both, only for dates someone picks: one cluster job
    # per well and sorter, on any computer of the cluster. Results in their own
    # folder, one subfolder per sorter. Everything but the sorter is
    # MEA-Analysis, with the options of the Settings page.
    sorting_enabled: bool = False
    sorting_output_dir: str = "/mnt/MaxwellData_Backup/MEA_Analysis_Sorting"
    # Lupin's software, which every computer reads.
    lupin_root: str = "/mnt/mea-cluster/lupin"
    # The computers it may use, one well on each at a time. Empty: every one configured.
    sorting_nodes: list = field(default_factory=list)
    sorting_max_jobs: int = 3
    sorting_cpus: int = 8
    sorting_mem_gb: int = 32
    sorting_hours: float = 6.0
    # Kilosort waits for this much free graphics memory (or 90% of a smaller
    # card's), at most sorting_gpu_wait_minutes.
    sorting_gpu_free_gb: int = 14
    sorting_gpu_wait_minutes: int = 120
    # Kilosort sometimes counts one spike twice, and the quality check then
    # turns good neurons away. Spikes of one neuron closer than this many
    # milliseconds are counted once (0.3 in the 2026-12 tests); 0 is off.
    kilosort_dup_fix_ms: float = 0.0
    # Lupin tends to list a strong neuron again as a small extra unit (15% of
    # the units it kept in the 2026-12 runs, Kilosort 2.5%). The quality check
    # turns a Lupin unit away when more than this part of its spikes are a
    # neighbour's; 0 is off.
    lupin_repeat_share: float = 0.5

    # Pause after a job releases its slot, before the next queued job starts.
    # CUDA memory is not always returned the instant a process exits, so a
    # queued Kilosort run starting immediately can still hit OOM. Applies to
    # GPU work only; activity scans are not delayed.
    gpu_cooldown_seconds: int = 5
    # How often a queued job re-checks for a free slot.
    queue_poll_seconds: int = 2
    # Ceiling for the adaptive scan back-off (see _next_poll_delay).
    max_poll_seconds: int = 600

    # --- Local staging ------------------------------------------------------
    # Run the analysis against local disk, then copy the results to the real
    # output directory.
    #
    # The pipeline writes a float32 binary of the whole recording under the
    # output directory, and Kilosort then reads it back many times. For a
    # MaxTwo well that is roughly 1024 channels x 20 kHz x 4 bytes = 82 MB per
    # second of recording, so a five-minute well is ~24 GB of scratch traffic —
    # all of it over the network mount, and all of it deleted afterwards by
    # --clean-up. Sending that to local disk leaves only the final results on
    # the NAS, which are small.
    #
    # Off by default: it needs free local space, and on a fast local output
    # directory it buys nothing.
    stage_locally: bool = False
    # Where to stage. Blank means <work_dir>/scratch.
    scratch_dir: str = ""
    # Refuse to stage unless this much space is free, and stop staging if a run
    # would take the volume below it.
    #
    # Measured on this dataset: one well of a ~16-minute recording produced an
    # 81 GB binary. The scratch volume here is a shared 19 TB disk sitting at
    # 99% full, so staging must be able to decline. Running someone else's
    # volume to zero would be a worse failure than a slow analysis.
    stage_min_free_gb: int = 200
    # Also copy the date's recordings to the scratch disk first, and analyse
    # the copies. The analysis reads a recording in small pieces, and from
    # the NAS that ran at 15-38 MB/s where one plain copy ran at ~115 MB/s,
    # the whole network link. Measured 2026-10-23, one run at a time:
    # 260825 15.1 min staged, 11.9 min copied first (98 s of it copying);
    # 260926 31.1 and 27.6 min (349 s). Needs stage_locally. The copies are
    # inside the run's scratch folder, so they go when it goes; the
    # recordings themselves are only ever read.
    copy_input_first: bool = False

    # --- Watchdog -----------------------------------------------------------
    # A driver that hangs rather than exits is worse than one that crashes: it
    # holds the GPU slot, so every job behind it waits too, and the run sits at
    # "Running" with nothing in the log for as long as the server is up. Both
    # limits below are measured against the job's own log file, which the
    # driver writes to continuously while it works.
    #
    # No output for this long means the job is stuck, not slow. Kilosort is
    # quiet during long GPU stretches, and a job reading from a busy network
    # mount can be starved for a long time while perfectly healthy — two runs
    # were killed at 45 minutes that were most likely only waiting on I/O. A
    # false kill costs hours of GPU work, a late kill costs a queue slot, so
    # this errs long.
    stall_minutes: int = 120
    # An absolute ceiling, whatever the log says. 0 disables it, and 0 is the
    # default: a folder of 18 wells at roughly an hour each is a 17-hour job
    # that is working perfectly. A 12-hour cap killed five of them. Whether a
    # job is stuck is answered by stall_minutes above — it watches for the job
    # going quiet, which is evidence. Elapsed time is not evidence of anything
    # except that the work is large.
    max_runtime_hours: float = 0.0
    # Seconds given to a killed process group to exit before SIGKILL.
    kill_grace_seconds: int = 20
    # The most memory one Network job may use, in GB. A noisy well can detect
    # hundreds of millions of spikes, and loading them once used all 63 GB and
    # took the server and the neighbouring job down with it. At the ceiling
    # only the well using the memory is stopped; the driver reports it as
    # failed and carries on with the next well.
    # 0 works it out: the RAM left after a reserve, shared between the Network
    # jobs allowed at once. A negative number turns the ceiling off.
    memory_limit_gb: float = 0.0

    settle_seconds: int = 600
    poll_seconds: int = 30
    require_finished_marker: bool = True
    # Treat folders that already exist when watching starts as complete, and
    # dispatch them on the first poll instead of waiting out the settle window.
    #
    # The settle window exists to catch a copy that is still in flight. If you
    # start the watcher *after* the copy finished, that wait buys nothing. This
    # is deliberately a manual assertion rather than something inferred: only
    # the operator knows whether the transfer is done. Folders that appear
    # *after* start are unaffected and still wait the full window.
    skip_settle_for_existing: bool = False

    # Execution
    #
    # These three describe THIS MACHINE, not what the user asked for. They are
    # re-resolved on every load and excluded from save(), so a config written on
    # one machine — or before the repos were split — cannot pin a stale
    # interpreter or driver path that no amount of re-running setup can fix.
    driver: str = DEFAULT_DRIVER
    # Interpreter for THIS tool (the activity scan runs in our own venv).
    python: str = sys.executable
    # Interpreter for run_pipeline_driver.py. Blank = auto-detect.
    #
    # This must be the environment the pipeline is installed in — pandas, torch,
    # kilosort, spikeinterface. Our virtualenv deliberately does not have them,
    # so launching the driver with it fails at `import pandas`.
    driver_python: str = ""
    # Write per-run logs beside the results as well as in the work dir, so the
    # log lives with the output it describes.
    logs_in_output: bool = True
    work_dir: str = str(DEFAULT_WORK_DIR)   # where state + logs are written
    dry_run: bool = False

    # --- AI report handoff --------------------------------------------------
    # What the report should contain, typed once in the UI and kept here. It is
    # written into every handoff folder next to skills.md; see handoff.py.
    ai_requirements: str = ""
    # Prepare a handoff automatically when a queued batch finishes.
    auto_handoff: bool = True

    # --- First-look report --------------------------------------------------
    # The lab's report for a whole project (BenShalomLab/MEA_Bench_Reports),
    # built on this machine after each AI_HANDOFF export with
    # `bash run.sh all PROJECT --config <first_look_config>`. See first_look.py.
    # Off until the report is set up here.
    first_look: bool = False
    first_look_dir: str = ""      # the MEA_Bench_Reports checkout, which holds run.sh
    first_look_config: str = ""   # its configuration file (tower.env)
    first_look_python: str = ""   # REPORT_PYTHON, the report's own environment

    # --- NWB ----------------------------------------------------------------
    # Convert each Network recording to NWB (one file per well) under
    # <output>/<project>/NWB/<project>/<date>/..., then analyse from the NWB
    # instead of the raw .h5. Off by default. See docs/NWB.md.
    nwb_convert: bool = False
    # Interpreter with NeuroConv/PyNWB. Blank = <repo>/.venv-nwb/bin/python.
    nwb_python: str = ""
    # "gzip" (portable: DANDI and any reader) or "maxwell" (needs MaxWell's plugin).
    nwb_compression: str = "gzip"

    # --- Old projects -------------------------------------------------------
    # Work through every date on the lab's master sheet whenever the bench is
    # free (backfill.py): oldest first, Network and Activity scan, spike
    # detection only, behind everyone and stopped for anyone. Off until
    # someone turns it on.
    backfill_enabled: bool = False
    backfill_sheet: str = "/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx"
    # No old date starts while the results disk has less than this free.
    backfill_min_free_gb: float = 1000.0
    # Projects, as the sheet names them, to do before the rest, and to leave
    # out. Set from the Old projects page.
    backfill_first: list = field(default_factory=list)
    backfill_skip: list = field(default_factory=list)

    def __post_init__(self) -> None:
        self.watch_dirs = [dict(e) for e in self.watch_dirs or [] if e.get("path")]
        self.slurm_nodes = [slurm_backend.clean_node(n) for n in self.slurm_nodes or []
                            if (n or {}).get("node")]
        if self.executor not in ("local", "slurm"):
            self.executor = "local"
        for k in ("backfill_first", "backfill_skip"):
            names = [str(n).strip() for n in getattr(self, k) or [] if str(n).strip()]
            setattr(self, k, list(dict.fromkeys(names)))
        if self.watch_dir:
            self.add_watch(self.watch_dir)
            self.watch_dir = ""

    # -- watched projects ---------------------------------------------------- #
    def add_watch(self, path: str, user: Optional[dict] = None) -> dict:
        """Add a project folder to watch (no checks; see check_watch_folder)."""
        path = str(path).rstrip("/") or "/"
        for e in self.watch_dirs:
            if same_path(e["path"], path):
                return e
        entry = {"path": path, "added_by": (user or {}).get("name") or "",
                 "added_by_email": (user or {}).get("email") or "",
                 "added_at": _now() if user else "", "paused": False}
        self.watch_dirs.append(entry)
        return entry

    def watch_entry(self, path: str) -> Optional[dict]:
        return next((e for e in self.watch_dirs if same_path(e["path"], path)), None)

    def watched(self, include_paused: bool = False) -> list[Path]:
        """Project folders to scan: the active ones, or all of them."""
        return [Path(e["path"]) for e in list(self.watch_dirs)
                if include_paused or not e.get("paused")]

    def input_roots(self) -> list[Path]:
        """Every watched folder, paused or not. Nothing may be written or
        deleted inside any of them."""
        return self.watched(include_paused=True)

    def watch_for(self, run_dir: Path | str) -> Optional[dict]:
        """The watched project a recording folder belongs to."""
        for e in list(self.watch_dirs):
            if path_is_within(run_dir, e["path"]):
                return e
        return None

    def watch_path_for_project(self, name: str) -> str:
        """The watched folder of a project, by its name; "" if not watched."""
        return next((e["path"] for e in list(self.watch_dirs)
                     if Path(e["path"]).name == name), "")

    @property
    def output_dir(self) -> Optional[str]:
        return self.driver_options.get("output_dir")

    @property
    def activity_out(self) -> Optional[str]:
        """Root of activity-scan results: the configured folder, else the output
        directory (each project then gets <output>/<project>/ActivityScan)."""
        return self.activity_output_dir or self.output_dir

    @staticmethod
    def project_of(run_dir: Path | str) -> str:
        """Project folder name for a recording folder: <project>/<date>."""
        return Path(run_dir).resolve().parent.name

    def project_dir(self, run_dir: Path | str) -> Optional[Path]:
        """<output>/<project> — where everything for this project lands, next
        to the pipeline's own <output>/<project>/<date>/... results."""
        return Path(self.output_dir) / self.project_of(run_dir) if self.output_dir else None

    def nwb_root_for(self, run_dir: Path | str) -> Optional[Path]:
        """<output>/<project>/NWB — the project name repeats inside it so that
        MEA-Analysis, which reads the project from the folder layout, files the
        results under <output>/<project>/<date>/... exactly as for raw files."""
        pd_ = self.project_dir(run_dir)
        return pd_ / "NWB" if pd_ else None

    def resolve_nwb_python(self) -> str:
        return self.nwb_python or str(Path(__file__).resolve().parent.parent / ".venv-nwb" / "bin" / "python")

    def activity_out_for(self, run_dir: Path | str) -> Optional[str]:
        """Activity-scan output for one recording folder.

        Kept per project: dates and chip ids repeat across projects (the same
        chip is reused), so a shared <output>/ActivityScan mixes them.
        """
        if self.activity_output_dir:
            return self.activity_output_dir
        pd_ = self.project_dir(run_dir)
        return str(pd_ / "ActivityScan") if pd_ else None

    def result_dir_for(self, run_dir: Path | str, job: str) -> Optional[str]:
        """Where one analysis of one recording folder writes its results:
        <output>/<project>/<date> for Network, <activity output>/<date> for
        the activity scan, <its own results>/<project>/<date> for the others."""
        date = Path(run_dir).name
        if job == JOB_ACTIVITY:
            base = self.activity_out_for(run_dir)
            return str(Path(base) / date) if base else None
        if job in WELL_JOBS:
            base = self.well_results_root(job)
            return str(Path(base) / self.project_of(run_dir) / date) if base else None
        pd_ = self.project_dir(run_dir)
        return str(pd_ / date) if pd_ else None

    def well_results_root(self, job: str) -> str:
        """The results folder of a lane that sends its wells to the cluster (WELL_JOBS)."""
        return {JOB_NEXTFLOW: self.nextflow_output_dir, JOB_CUSTOM: self.custom_output_dir,
                JOB_AXON: self.axon_output_dir,
                **{j: str(Path(self.sorting_output_dir) / sorter_lane.LABEL[j]) if self.sorting_output_dir else ""
                   for j in SORTERS}}[job]

    def enabled_jobs(self) -> list[str]:
        jobs = []
        if self.run_network:
            jobs.append(JOB_NETWORK)
        if self.run_activity:
            jobs.append(JOB_ACTIVITY)
        return jobs

    def resolve_driver_python(self) -> str:
        """Interpreter to launch the driver with (configured, else detected)."""
        if self.driver_python:
            return self.driver_python
        repo = Path(self.driver).parent if self.driver else None
        return find_driver_python(repo).get("python") or self.python

    def subfolder_for(self, job: str) -> str:
        return {JOB_ACTIVITY: self.activity_subfolder,
                JOB_AXON: self.axon_subfolder}.get(job, self.assay_subfolder)

    # Environment-derived; re-resolved every load, never written to disk.
    ENV_FIELDS = ("driver", "python", "work_dir")

    @classmethod
    def load(cls, path: Path) -> "JobConfig":
        """Load saved intent and re-resolve the environment fresh.

        Anything in ENV_FIELDS found in an old file is discarded with a warning:
        those paths belong to whichever machine and layout wrote them, and
        honouring them is how a stale interpreter survives a reinstall.
        """
        data = json.loads(Path(path).read_text())

        stale = {k: data.pop(k) for k in cls.ENV_FIELDS if k in data}
        if stale:
            LOG.info("Ignoring machine-specific values in %s (re-resolved): %s",
                     path.name, ", ".join(f"{k}={v}" for k, v in stale.items()))

        opts = default_options()
        opts.update(data.get("driver_options") or {})
        data["driver_options"] = opts
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            LOG.warning("%s: ignoring settings this version does not know: %s. The next save drops them.",
                        path.name, ", ".join(unknown))
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        if cfg.nextflow_only_units:
            try:
                LOG.info("Nextflow sorts only the %d well(s) listed in %s",
                         len(cfg.wells_to_sort()), cfg.nextflow_only_units)
            except ValueError as exc:
                LOG.warning("Nextflow sorts nothing until this is fixed: %s", exc)

        # Re-resolve from this machine, now.
        cfg.driver = _default_driver() or cfg.driver
        return cfg

    def save(self, path: Path) -> None:
        """Persist user intent only — never this machine's paths."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: v for k, v in asdict(self).items() if k not in self.ENV_FIELDS}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)

    def write_paths(self) -> dict[str, Optional[str]]:
        """Everywhere this tool or the pipeline writes."""
        return {
            "Output path": self.output_dir,
            "Activity scan output path": self.activity_out if self.run_activity else None,
            "Checkpoint directory": self.driver_options.get("checkpoint_dir"),
            "Scratch directory": self.scratch_dir if self.stage_locally else None,
            "Work directory": self.work_dir,
        }

    def writes_inside_input(self) -> dict[str, list[str]]:
        """{watched folder: names of the write paths inside it}."""
        out: dict[str, list[str]] = {}
        for root in self.input_roots():
            inside = [name for name, path in self.write_paths().items()
                      if path and path_is_within(path, root)]
            if inside:
                out[str(root)] = inside
        return out

    def on_cluster(self, job: str) -> bool:
        """Whether this kind of analysis goes to the Slurm cluster. Nextflow,
        custom pipelines, axonal tracking and a chosen sorter run nowhere else."""
        return (job in WELL_JOBS or (job == JOB_NETWORK and self.executor == "slurm")) \
            and not self.dry_run

    def wells_to_sort(self) -> set[str]:
        """The unit ids in nextflow_only_units, spelled as unit_name spells
        them. ValueError, for people to read, when there are none to use."""
        path = self.nextflow_only_units
        try:
            lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
        except (OSError, TypeError, ValueError) as exc:
            raise ValueError(f"could not read the list of wells to sort ({path}): {exc}")
        listed = {nextflow_lane.unit_name(ln.split("#")[0].strip()) for ln in lines
                  if ln.split("#")[0].strip()}
        if not listed:
            raise ValueError(f"the list of wells to sort ({path}) is empty")
        return listed

    def nextflow_problems(self) -> list[str]:
        """Why a date cannot be given to the Nextflow lane now, if it cannot."""
        if not self.nextflow_enabled:
            return ["The Nextflow lane is switched off (Settings → Where analyses run)."]
        errs = []
        if self.executor != "slurm":
            errs.append("The Nextflow lane runs on the cluster: set “Where analyses run” to the cluster.")
        if not (Path(self.nextflow_root) / "mea_env.sh").is_file():
            errs.append(f"No Nextflow setup at {self.nextflow_root} (mea_env.sh).")
        configured = {n["node"] for n in self.slurm_nodes}
        if not self.nextflow_nodes or any(n not in nextflow_lane.TOWERS or n not in configured
                                         for n in self.nextflow_nodes):
            errs.append("Choose labtower1 or labtower2 for Nextflow and check its cluster settings.")
        out = Path(self.nextflow_output_dir or "")
        if not self.nextflow_output_dir or not out.is_absolute():
            errs.append("Give the Nextflow results folder as a full path.")
        elif any(root and (path_is_within(out, root) or path_is_within(root, out))
                 for root in (self.output_dir, self.activity_out)):
            errs.append("Neither pipeline’s results folder can be inside the other.")
        elif self.unsafe_nextflow_output(out):
            errs.append("Nextflow results must be outside the recordings folder and the NAS.")
        if not 1 <= self.nextflow_cpus <= 24 or not 1 <= self.nextflow_mem_gb <= 48:
            errs.append("A Nextflow job can ask for at most 24 CPUs and 48 GB (one cluster computer).")
        if not 0.1 <= self.nextflow_hours <= 24:
            errs.append("The cluster allows a job at most 24 hours.")
        if self.nextflow_only_units:
            try:
                self.wells_to_sort()
            except ValueError as exc:
                errs.append(f"Nothing can be sorted: {exc}.")
        return errs

    def custom_problems(self, recipe: Optional[dict] = None) -> list[str]:
        """Why a date cannot be given a custom pipeline now (this recipe, if
        one is named), if it cannot."""
        if not self.custom_enabled:
            return ["Custom pipelines are switched off (Settings → Where analyses run)."]
        errs = []
        if self.executor != "slurm":
            errs.append("Custom pipelines run on the cluster: set “Where analyses run” to the cluster.")
        configured = {n["node"] for n in self.slurm_nodes}
        if not self.nextflow_nodes or any(n not in nextflow_lane.TOWERS or n not in configured
                                         for n in self.nextflow_nodes):
            errs.append("Choose labtower1 or labtower2 for these runs and check its cluster settings.")
        out = Path(self.custom_output_dir or "")
        if not self.custom_output_dir or not out.is_absolute():
            errs.append("Give the custom pipelines’ results folder as a full path.")
        elif any(root and (path_is_within(out, root) or path_is_within(root, out))
                 for root in (self.output_dir, self.activity_out, self.nextflow_output_dir)):
            errs.append("The custom pipelines’ results folder must be separate from the other pipelines’.")
        elif self.unsafe_nextflow_output(out):
            errs.append("Custom pipeline results must be outside the recordings folder and the NAS.")
        if not 1 <= self.nextflow_cpus <= 24 or not 1 <= self.nextflow_mem_gb <= 48:
            errs.append("A job can ask for at most 24 CPUs and 48 GB (one cluster computer).")
        if recipe is not None:
            errs += recipes.problems(recipe.get("steps") or {}, self.nextflow_import_ready)
            if recipes.plan(recipe)["nextflow"] and not (Path(self.nextflow_root) / "mea_env.sh").is_file():
                errs.append(f"No Nextflow setup at {self.nextflow_root} (mea_env.sh).")
        return errs

    def axon_computers(self) -> list[dict]:
        """The configured cluster computers axonal tracking may use."""
        return [n for n in self.slurm_nodes
                if n.get("node") and (not self.axon_nodes or n["node"] in self.axon_nodes)]

    def axon_problems(self) -> list[str]:
        """Why a date cannot be given to axonal tracking now, if it cannot."""
        if not self.axon_enabled:
            return ["Axonal tracking is switched off (Settings → Where analyses run)."]
        errs = []
        if self.executor != "slurm":
            errs.append("Axonal tracking runs on the cluster: set “Where analyses run” to the cluster.")
        if not (Path(self.axon_root) / "modules" / "mea_modules").is_dir():
            errs.append(f"No axonal tracking software at {self.axon_root}.")
        if not self.axon_computers():
            errs.append("Add a cluster computer for axonal tracking (Settings → Where analyses run).")
        out = Path(self.axon_output_dir or "")
        if not self.axon_output_dir or not out.is_absolute():
            errs.append("Give the axonal tracking results folder as a full path.")
        elif any(root and (path_is_within(out, root) or path_is_within(root, out))
                 for root in (self.output_dir, self.activity_out, self.nextflow_output_dir,
                              self.custom_output_dir)):
            errs.append("The axonal tracking results folder must be separate from the other results folders.")
        elif self.unsafe_nextflow_output(out):
            errs.append("Axonal tracking results must be outside the recordings folder and the NAS.")
        if not 1 <= self.axon_cpus <= 24 or not 1 <= self.axon_mem_gb <= 48:
            errs.append("An axonal tracking job can ask for at most 24 CPUs and 48 GB (one cluster computer).")
        if not 0.1 <= self.axon_hours <= 24:
            errs.append("The cluster allows a job at most 24 hours.")
        return errs

    def sorting_computers(self) -> list[dict]:
        """The configured cluster computers a chosen sorter may use."""
        return [n for n in self.slurm_nodes
                if n.get("node") and (not self.sorting_nodes or n["node"] in self.sorting_nodes)]

    def sorting_problems(self, jobs: tuple = SORTERS) -> list[str]:
        """Why a date cannot be sorted with these sorters now, if it cannot."""
        if not self.sorting_enabled:
            return ["The choice of spike sorter is switched off (Settings → Where analyses run)."]
        errs = []
        if self.executor != "slurm":
            errs.append("Spike sorting with a chosen sorter runs on the cluster: set “Where analyses run” "
                        "to the cluster.")
        if JOB_LUPIN in jobs and not (Path(self.lupin_root) / "venv" / "bin").is_dir():
            errs.append(f"No Lupin software at {self.lupin_root}.")
        if not self.sorting_computers():
            errs.append("Add a cluster computer for spike sorting (Settings → Where analyses run).")
        out = Path(self.sorting_output_dir or "")
        if not self.sorting_output_dir or not out.is_absolute():
            errs.append("Give the spike sorting results folder as a full path.")
        elif any(root and (path_is_within(out, root) or path_is_within(root, out))
                 for root in (self.output_dir, self.activity_out, self.nextflow_output_dir,
                              self.custom_output_dir, self.axon_output_dir)):
            errs.append("The spike sorting results folder must be separate from the other results folders.")
        elif self.unsafe_nextflow_output(out):
            errs.append("Spike sorting results must be outside the recordings folder and the NAS.")
        if not 1 <= self.sorting_cpus <= 24 or not 1 <= self.sorting_mem_gb <= 48:
            errs.append("A spike sorting job can ask for at most 24 CPUs and 48 GB (one cluster computer).")
        if not 0.1 <= self.sorting_hours <= 24:
            errs.append("The cluster allows a job at most 24 hours.")
        if not 0 <= self.kilosort_dup_fix_ms <= 1:
            errs.append("Kilosort’s double-count limit must be between 0 and 1 ms.")
        if not 0 <= self.lupin_repeat_share < 1:
            errs.append("Lupin’s repeat limit must be at least 0 and below 1.")
        return errs

    def unsafe_nextflow_output(self, path: Path) -> bool:
        sources = [self.slurm_nas_here, "/mnt/benshalom-nas", "/mnt/ben-shalom_nas", *self.input_roots()]
        return any(root and path_is_within(path, root) for root in sources)

    def validate_cluster(self) -> list[str]:
        """What running Network analyses on the cluster needs."""
        if self.executor != "slurm" or not self.run_network:
            return []
        errs = slurm_backend.node_problems(self.slurm_nodes)
        if not os.access(self.slurm_client, os.X_OK):
            errs.append(f"The cluster client {self.slurm_client} is not installed on this machine.")
        if not self.slurm_nas_here or not Path(self.slurm_nas_here).is_dir():
            errs.append("Give the folder where the NAS is mounted on this machine "
                        "(Settings → Where analyses run).")
        if self.nwb_convert:
            errs.append("NWB conversion runs on this machine only; turn it off to use the cluster.")
        flags = [f for f in ("config", "checkpoint_dir", "reference") if self.driver_options.get(f)]
        if flags:
            errs.append("The pipeline option" + ("s " if len(flags) > 1 else " ")
                        + ", ".join("--" + f.replace("_", "-") for f in flags)
                        + " name a folder on this machine, which the cluster's computers cannot see.")
        if not 1 <= self.slurm_cpus <= 24:
            errs.append("Cluster CPUs per date must be 1 to 24.")
        if not 1 <= self.slurm_mem_gb <= 48:
            errs.append("Cluster memory per date must be 1 to 48 GB.")
        if not 0.1 <= self.slurm_hours <= 24:
            errs.append("The cluster time limit must be up to 24 hours.")
        if self.slurm_max_jobs < 1:
            errs.append("Send at least one date to the cluster at a time.")
        for name, path in (("cluster results folder", self.slurm_results_dir),
                           ("cluster scratch folder", self.slurm_scratch_dir)):
            if not path.startswith("/") or len(Path(path).parts) < 3:
                errs.append(f"The {name} must be a full path, at least two folders deep.")
        res = Path(self.slurm_results_dir)
        if res.is_absolute() and not (res.is_dir() or res.parent.is_dir()):
            errs.append(f"This server cannot see the cluster results folder {res}. Is it in the "
                        "lab-jobs group? Restart it from a fresh login after being added.")
        elif res.is_absolute() and not os.access(res if res.is_dir() else res.parent, os.W_OK):
            errs.append(f"This server cannot write to {res if res.is_dir() else res.parent}. "
                        "It must run in the lab-jobs group (restart it from a fresh login after "
                        "being added).")
        return errs

    def validate_watching(self) -> list[str]:
        """validate(), plus what watching for new recordings needs."""
        errs = self.validate()
        if not self.watched():
            errs.insert(0, "Add a project to watch first (Settings → Watched projects)"
                        if not self.watch_dirs else
                        "Every watched project is paused. Resume one to watch for new recordings.")
        return errs

    def validate(self) -> list[str]:
        errs: list[str] = []
        for root in self.watched():
            if not root.is_dir():
                errs.append(f"The watched project folder does not exist or cannot be read: "
                            f"{root}. Pause or remove it under Settings → Watched projects.")
        if not self.enabled_jobs():
            errs.append("Enable at least one analysis (Network or Activity scan).")
        errs += self.validate_cluster()
        if self.run_network and not self.driver:
            errs.append(
                "MEA-Analysis checkout not found. Set MEA_REPO in config.env, "
                "pass --mea-repo, or place the repo beside this one.")
        elif self.run_network and not Path(self.driver).exists():
            errs.append(
                f"run_pipeline_driver.py not found at: {self.driver}. "
                "Set MEA_REPO (or --mea-repo) to your MEA-Analysis checkout.")
        if self.run_network and self.nwb_convert and not Path(self.resolve_nwb_python()).exists():
            errs.append(
                f"NWB conversion is on, but its Python environment was not found at "
                f"{self.resolve_nwb_python()}. Run ./setup-nwb.sh once, or turn NWB conversion off.")
        if self.run_activity and not ACTIVITY_SCRIPT.exists():
            errs.append(f"activity_scan.py not found at: {ACTIVITY_SCRIPT}")
        # The input directories are read-only, always. Anything this tool or
        # the pipeline writes must land outside every one of them, so refuse
        # before creating a single directory — the mkdir checks below would
        # otherwise create one.
        inside = self.writes_inside_input()
        for root, names in inside.items():
            errs.append(
                f"{', '.join(names)} lies inside the watched project folder {root}. "
                "Recordings are read-only — choose a location outside it.")
        if inside:
            return errs
        out = self.output_dir
        if out:
            problem = cannot_write(out)
            if problem:
                errs.append(f"Output path is not writable: {out} ({problem})")
        act = self.activity_out if self.run_activity else None
        if act and act != out:
            problem = cannot_write(act)
            if problem:
                errs.append(f"Activity scan output path is not writable: {act} ({problem})")
        if self.settle_seconds < 1:
            errs.append("settle_seconds must be >= 1")
        if self.poll_seconds < 1:
            errs.append("poll_seconds must be >= 1")
        return errs


# --------------------------------------------------------------------------- #
# State store (idempotency + UI status feed)
# --------------------------------------------------------------------------- #
class StateStore:
    """Tracks each run's lifecycle. Written to the watcher host, never to the data server."""

    TERMINAL = {"done", "failed"}
    # A run in any of these states must never be dispatched again.
    # "detected" is the dry-run outcome and counts as claimed. "held" was taken
    # off the queue by hand: it waits for someone to resume it, so neither the
    # scan loop nor a restart may start it.
    CLAIMED = {"detected", "dispatched", "running", "done", "failed", "held"}

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        # Called after every update with (key, merged entry, changed fields);
        # the run history hangs off this. Must never break an update.
        self.on_update = None
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text())
            except (json.JSONDecodeError, OSError) as exc:
                LOG.warning("Unreadable state file %s (%s); starting fresh", self.path, exc)

    # Every accessor takes the lock: the scan loop and each job thread write
    # while the API reads for /api/status, so unsynchronised reads could observe
    # a half-updated entry or race the dict against a concurrent write.
    def get(self, key: str) -> dict:
        with self._lock:
            return dict(self._data.get(key, {}))

    def status(self, key: str) -> Optional[str]:
        with self._lock:
            entry = self._data.get(key)
            return entry.get("status") if entry else None

    def is_claimed(self, key: str) -> bool:
        return self.status(key) in self.CLAIMED

    def update(self, key: str, **fields) -> None:
        with self._lock:
            entry = self._data.setdefault(key, {"run": Path(key).name})
            entry.update(fields)
            self._flush()
            snapshot = dict(entry)
        hook = self.on_update
        if hook is not None:
            try:
                hook(key, snapshot, fields)
            except Exception:  # noqa: BLE001
                LOG.exception("State update hook failed for %s", key)

    def all(self) -> dict[str, dict]:
        """Deep-enough copy for a consistent snapshot while jobs are running."""
        with self._lock:
            return {k: dict(v) for k, v in self._data.items()}

    def reset(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)
            self._flush()

    def _flush(self) -> None:
        # A temp name unique to this writer. The shared "watcher_state.tmp"
        # was safe only while exactly one StateStore existed; when a second
        # watcher appeared, both wrote that one path and whichever replaced()
        # second found the file already gone — FileNotFoundError, taking the
        # whole scan cycle down with it and losing the update. The duplicate
        # watcher is fixed at its source, but a state file is the wrong place
        # to rely on that holding.
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}."
                                  f"{threading.get_ident():x}.tmp")
        try:
            tmp.write_text(json.dumps(self._data, indent=2, sort_keys=True))
            tmp.replace(self.path)
        except OSError:
            tmp.unlink(missing_ok=True)
            raise


# --------------------------------------------------------------------------- #
# Completion detection (read-only)
# --------------------------------------------------------------------------- #
def folder_fingerprint(folder: Path) -> tuple[int, int, float]:
    """(file_count, total_bytes, max_mtime) over the whole tree.

    An identical fingerprint at two points in time means the copy is finished.
    Returns a sentinel that never compares equal if a file vanishes mid-scan.
    """
    count = 0
    total = 0
    newest = 0.0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                st = (Path(root) / name).stat()
            except OSError:
                return (-1, -1, time.time())
            count += 1
            total += st.st_size
            newest = max(newest, st.st_mtime)
    return (count, total, newest)


def _metadata_says_finished(meta: Path) -> bool:
    """True if this mxassay.metadata records ``finished=`` under ``[runtime]``."""
    try:
        text = meta.read_text(errors="ignore")
    except OSError:
        return False
    in_runtime = False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_runtime = line.lower() == "[runtime]"
        elif in_runtime and line.startswith("finished=") and len(line) > len("finished="):
            return True
    return False


# A MaxWell folder is <date>/<chip>/<assay>/<run>/data.raw.h5 — four levels
# below the folder that gets dispatched. Walk a little deeper than that for
# odd layouts, but no further: an unbounded rglob over a network mount is what
# made the folder picker take minutes while a job was reading the same mount.
MAX_RECORDING_DEPTH = 6
# Listings are cached briefly so one click in the UI (browse, then inspect,
# then queue) reads each folder from the NAS once, not three or four times.
LISTING_TTL_SECONDS = 30.0
_listing_cache: dict[tuple[str, str], tuple[float, list[Path]]] = {}
_listing_lock = threading.Lock()


class ListingTimeout(Exception):
    """A listing passed its deadline. Nothing is cached for that folder."""


class SummaryError(Exception):
    """A project summary could not be merged (Watcher._merge_summaries)."""


def list_h5(run_dir: Path, h5_glob: str = "data.raw.h5",
            max_age: float = LISTING_TTL_SECONDS,
            deadline: Optional[float] = None) -> list[Path]:
    """Every file under ``run_dir`` matching ``h5_glob``, depth-limited, cached.

    One pruned ``os.walk`` answers every question asked of a folder — which
    recordings it holds, which assays, where their metadata sits — so callers
    share this rather than each running their own ``rglob``. Read-only.

    With ``deadline`` (a ``time.time()`` value), gives up with
    ``ListingTimeout`` once it passes: a whole lab's folder on the NAS takes
    minutes to walk, and the folder picker must not wait for that.
    """
    import fnmatch
    key = (str(run_dir), h5_glob)
    now = time.time()
    if max_age > 0:
        with _listing_lock:
            hit = _listing_cache.get(key)
        if hit and now - hit[0] < max_age:
            return list(hit[1])

    root = str(run_dir)
    base_depth = root.rstrip(os.sep).count(os.sep)
    found: list[Path] = []
    for cur, dirs, files in os.walk(root):
        if deadline is not None and time.time() > deadline:
            raise ListingTimeout(root)
        if cur.rstrip(os.sep).count(os.sep) - base_depth >= MAX_RECORDING_DEPTH:
            dirs[:] = []
        else:
            dirs[:] = [d for d in dirs if not d.startswith(".")]
        found.extend(Path(cur) / f for f in files if fnmatch.fnmatch(f, h5_glob))
    found.sort()
    with _listing_lock:
        _listing_cache[key] = (now, found)
        if len(_listing_cache) > 2000:
            for k in sorted(_listing_cache, key=lambda k: _listing_cache[k][0])[:1000]:
                _listing_cache.pop(k, None)
    return list(found)


def has_finished_marker(run_dir: Path, h5_glob: str = "data.raw.h5",
                        assay_subfolder: str = "Network",
                        listing: Optional[list[Path]] = None) -> bool:
    """Whether every recording in this folder has been marked complete by MaxWell.

    MaxWell writes ``mxassay.metadata`` **next to each recording**, so in a
    nested layout (``<chip>/Network/<run_id>/data.raw.h5``) the marker lives in
    the run folder, not at the top of the dispatched folder. Check the sibling
    metadata of every qualifying recording, and require all of them.

    Falls back to a metadata file at the folder root for flat layouts.
    """
    allh5 = listing if listing is not None else list_h5(run_dir, h5_glob)
    recordings = [p for p in allh5 if not assay_subfolder or assay_subfolder in p.parts]
    if not recordings:
        recordings = allh5

    metas = [r.parent / "mxassay.metadata" for r in recordings]
    metas = [m for m in metas if m.exists()]

    if metas:
        return all(_metadata_says_finished(m) for m in metas)

    root_meta = run_dir / "mxassay.metadata"
    if root_meta.exists():
        return _metadata_says_finished(root_meta)
    return False


def find_recordings(run_dir: Path, h5_glob: str, assay_subfolder: str = "Network",
                    max_age: float = LISTING_TTL_SECONDS) -> list[Path]:
    """Recordings that the driver would actually process.

    Mirrors ``helper_functions.find_files_with_subfolder``: in directory mode the
    driver only accepts ``data.raw.h5`` files that have ``assay_subfolder`` as a
    path component, which is how ActivityScan recordings get excluded.
    """
    found = list_h5(run_dir, h5_glob, max_age=max_age)
    if not assay_subfolder:
        return found
    return [p for p in found if assay_subfolder in p.parts]


NETWORK_FS = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs", "afs"}


def network_mounts() -> list[str]:
    """Mount points of network filesystems, such as the lab NAS. Scratch
    clean-up refuses to delete anything that overlaps one."""
    try:
        with open("/proc/mounts") as fh:
            rows = [line.split() for line in fh]
    except OSError:
        return []
    # /proc/mounts escapes spaces in mount points as \040.
    return [r[1].replace("\\040", " ") for r in rows if len(r) > 2 and r[2] in NETWORK_FS]


def find_recording(run_dir: Path, h5_glob: str, assay_subfolder: str = "Network") -> Optional[Path]:
    """First qualifying recording, falling back to any recording.

    The fallback covers flattened layouts (``<run>/data.raw.h5`` with no assay
    subfolder), which the driver can still handle in single-file mode.
    """
    found = list_h5(run_dir, h5_glob)
    hits = [p for p in found if not assay_subfolder or assay_subfolder in p.parts]
    if hits:
        return hits[0]
    return found[0] if found else None


def path_is_within(child: str | Path, parent: str | Path) -> bool:
    """True if ``child`` is ``parent`` or lies anywhere beneath it."""
    try:
        c = Path(child).expanduser().resolve()
        p = Path(parent).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    return c == p or p in c.parents


def same_path(a: str | Path, b: str | Path) -> bool:
    return path_is_within(a, b) and path_is_within(b, a)


def true_case(path: str | Path, _listed: Optional[dict] = None) -> str:
    """The path spelled the way its folders are named.

    The NAS ignores case, so ``.../kohlLab/...`` opens ``.../KohlLab/...``, but
    the two spellings are different keys to everything here: a date queued
    under one did not show as analysed under the other, and was run again.
    Each part that is not listed in its folder takes the one name there that
    matches it ignoring case. A part that cannot be checked is kept as typed.
    ``_listed`` shares folder listings between calls.
    """
    p = Path(path).expanduser()
    if not p.is_absolute():
        return str(p)
    listed = {} if _listed is None else _listed
    cur = Path(p.anchor)
    for part in p.parts[1:]:
        if cur not in listed:
            try:
                listed[cur] = os.listdir(cur)
            except OSError:
                listed[cur] = None
        names = listed[cur]
        if names is not None and part not in names:
            hits = [n for n in names if n.lower() == part.lower()]
            if len(hits) == 1:
                part = hits[0]
        cur = cur / part
    return str(cur)


# MaxWell date folders are YYMMDD.
DATE_FOLDER = re.compile(r"^\d{6}$")
# Assay folders inside a chip folder: <date>/<chip>/<assay>/<run>/data.raw.h5.
ASSAY_FOLDERS = ("Network", "ActivityScan")


def _subdirs(path: Path) -> list[Path]:
    try:
        return sorted(c for c in path.iterdir() if c.is_dir() and not c.name.startswith("."))
    except OSError:
        return []


def check_watch_folder(path: str | Path) -> dict:
    """Whether a folder is a project folder that can be watched.

    The lab's layout is <lab>/<project>/<project>/<date>/<chip>/<assay>/<run>,
    and only the inner <project> folder works: the watcher treats each folder
    inside the watched one as a recording date. Picking the lab folder, or the
    outer of the two project folders, used to be accepted silently, and every
    project then looked like one date. This says which folder was picked and
    which to pick instead. It only lists folders (two levels at most), so it
    is quick on the NAS.

    Returns {"ok", "kind", "say", "suggestions", "dates"}. kind is one of
    project, new (no dates yet), other (no date folders), lab, outer, date,
    missing.
    """
    p = Path(str(path).rstrip("/") or "/").expanduser()
    if not p.is_dir():
        return {"ok": False, "kind": "missing", "dates": 0, "suggestions": [],
                "say": f"This folder does not exist or cannot be read: {p}"}
    kids = _subdirs(p)
    dates = [c for c in kids if DATE_FOLDER.match(c.name)]

    if DATE_FOLDER.match(p.name) and any((c / a).is_dir() for c in kids for a in ASSAY_FOLDERS):
        return {"ok": False, "kind": "date", "dates": 0, "suggestions": [str(p.parent)],
                "say": f"{p.name} is a recording date, not a project. Watch the project "
                       f"folder that holds the dates: {p.parent}"}
    twin = p / p.name
    if not dates and twin.is_dir():
        return {"ok": False, "kind": "outer", "dates": 0, "suggestions": [str(twin)],
                "say": f"This is the outer {p.name} folder. The recording dates are one level "
                       f"down, in {twin}. Watch that one."}
    if dates:
        return {"ok": True, "kind": "project", "dates": len(dates), "suggestions": [],
                "say": f"Project {p.name}: {len(dates)} recording date"
                       f"{'' if len(dates) == 1 else 's'} found."}
    # A lab folder: its folders are projects, each <project>/<project>/<date>
    # or <project>/<date>.
    projects = []
    for c in kids:
        inner = c / c.name
        if inner.is_dir():
            projects.append(str(inner))
        elif any(DATE_FOLDER.match(g.name) for g in _subdirs(c)):
            projects.append(str(c))
    if projects:
        return {"ok": False, "kind": "lab", "dates": 0, "suggestions": projects,
                "say": f"This folder holds {len(projects)} project"
                       f"{'' if len(projects) == 1 else 's'}, not recording dates. "
                       "Pick one project to watch."}
    if not kids:
        return {"ok": True, "kind": "new", "dates": 0, "suggestions": [],
                "say": f"Project {p.name}: no recordings yet. New dates are picked up "
                       "as they are copied in."}
    return {"ok": True, "kind": "other", "dates": 0, "suggestions": [],
            "say": f"No date folders (like 260929) were found in {p.name}. Each folder in it "
                   "will be treated as one recording date."}


def cannot_write(folder: str | Path) -> Optional[str]:
    """Why this server cannot save results in ``folder``, or None if it can.
    An existing folder can still belong to someone else, so actually try
    creating (and removing) a file there rather than trusting mkdir."""
    path = Path(folder).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".mea-write-test-{os.getpid()}-{threading.get_ident()}"
        probe.write_text("")
        probe.unlink()
    except OSError as exc:
        try:
            import pwd
            me = pwd.getpwuid(os.getuid()).pw_name
        except Exception:                                   # noqa: BLE001
            me = "this server"
        return (f"{exc.strerror or exc}. The analysis runs as the user '{me}', which may not "
                "save files there. Ask the folder's owner to allow it, or choose another folder")
    return None


# --------------------------------------------------------------------------- #
# Watcher
# --------------------------------------------------------------------------- #
class Watcher:
    """Polls the watch directory and dispatches completed runs to the pipeline."""

    # How the computer is shared between everyone's analyses: how many run at
    # once, and where. The slots are sized from these when the watcher starts,
    # so they can only change while nothing is in line or running.
    SHARED_SETTINGS = ("max_concurrent_network", "max_concurrent_activity",
                       "executor", "slurm_max_jobs", "nextflow_max_jobs")

    def __init__(self, cfg: JobConfig, on_event: Optional[Callable[[str, dict], None]] = None,
                 reconcile: bool = True):
        # A job's own copy of the settings, on the threads working for it.
        self._job_cfg = threading.local()
        self.cfg = cfg
        self.work_dir = Path(cfg.work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = self.work_dir / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.state = StateStore(self.work_dir / "watcher_state.json")
        self.on_event = on_event or (lambda *_: None)

        # Permanent run history (see history.py). Only the real watcher keeps
        # it; a throwaway Watcher (command preview) must not write. Attached
        # before _reconcile_state so runs left in flight are closed properly.
        self.history = None
        if reconcile:
            try:
                from history import RunHistory
                self.history = RunHistory(self.work_dir / "run_history.sqlite",
                                          settings_snapshot=self._settings_snapshot)
                imported = self.history.import_state(self.state.all())
                if imported:
                    LOG.info("Run history started with %d run(s) from the state file", imported)
                self.state.on_update = self.history.record
            except Exception:  # noqa: BLE001
                LOG.exception("Run history unavailable; analyses are unaffected")
                self.history = None

        # Two separate signals. `_stop` ends the scan loop; `_halt` ends the
        # worker threads. Stopping the watcher should stop it looking for new
        # folders, not abandon work already queued — a queued Kilosort job that
        # is waiting for the GPU must survive someone pressing Stop.
        self._stop = threading.Event()
        self._halt = threading.Event()
        # Runs to end one by one: key -> "held" (taken off the queue, kept for
        # later), "preempted" (an old project making room for a person's run;
        # started again later) or "stopped" (Stop all). _halt is for the server shutting
        # down; it stays set until the next start, so using it for Stop all
        # also cancelled anything queued by hand afterwards.
        self._cancel: dict[str, str] = {}
        self._thread: Optional[threading.Thread] = None
        # run_key -> (fingerprint, observed_at) from the previous poll
        self._prints: dict[str, tuple[tuple[int, int, float], float]] = {}

        # One semaphore per analysis type. Acquired inside the worker thread, so
        # a queued job holds no resources while it waits.
        self._slots = self._make_slots(cfg)
        # The order jobs take a free slot in: first come, first served, across
        # every watched project. A semaphore on its own mostly keeps that
        # order but does not promise it (a job arriving just as a slot frees
        # can go first), and cannot say where in line a job is.
        self._line: dict[str, list[str]] = {JOB_NETWORK: [], JOB_ACTIVITY: []}
        # Priority runs: in line ahead of every regular run, first come first
        # served among themselves. Nothing running is stopped for them.
        self._priority: set[str] = set()
        # Old projects from the master sheet (backfill.py): behind every
        # person's run, and stopped ("preempted") when a person's run is
        # waiting for their slot.
        self._backfill: set[str] = set()
        self._line_cv = threading.Condition()
        self._active: dict[str, int] = {JOB_NETWORK: 0, JOB_ACTIVITY: 0}
        self._preexisting: set[str] = set()
        self._preflight: Optional[dict] = None
        self._active_lock = threading.Lock()

        # Batches queued by hand from the UI. Each is a set of state keys; when
        # all of them reach a terminal status the batch is finished and its
        # on-completion hook runs exactly once.
        # A throwaway Watcher (the UI's command preview) shares this state file
        # with the live one, and must not mark the live one's jobs interrupted.
        if reconcile:
            self._stop_leftover_jobs()
            self._reconcile_state()

        # Walking the watch directory is the most expensive thing this class
        # does, so the result is shared between the scan loop and the UI.
        self._cand_cache: Optional[tuple[float, list]] = None
        self._cand_lock = threading.Lock()
        # Watched folder -> when the scan last listed it.
        self._checked_at: dict[str, str] = {}
        self._cand_refreshing = False
        # pids this server started, so processes it did not can be spotted.
        self._own_pids: set[int] = set()
        self._walk_lock = threading.Lock()
        # folder -> the jobs it offers. Kept so a folder whose work is already
        # claimed is never deep-read again; cleared when state is reset.
        self._jobs_cache: dict[str, list[str]] = {}

        self._batches: dict[str, dict] = {}
        self._batch_lock = threading.Lock()
        # Runs queued by hand and not yet ended: their batch reports them.
        self._hand_queued: set[str] = set()
        # Scratch space promised to staged runs still in flight, so two jobs
        # starting together cannot each pass the free-space check and then
        # jointly take the disk below stage_min_free_gb.
        self._stage_reserved: dict[str, float] = {}
        self._stage_lock = threading.Lock()
        self._summary_lock = threading.Lock()
        self.on_batch_done: Optional[Callable[[dict], None]] = None
        # Who pressed "Watch for new": dates the scan loop picks up are
        # recorded as started by them. {"name", "email"} or None.
        self.watch_owner: Optional[dict] = None
        # Deciding to start a folder and marking it started happen together:
        # two people queueing the same date at once, or a person and the scan
        # loop, must not both start it.
        self._queue_lock = threading.RLock()
        # Starting to watch takes a while (it checks the pipeline and lists
        # the folders). A pause or a queue reset pressed meanwhile must wait
        # for the start and then undo it, not find "not watching" and let the
        # start finish afterwards.
        self._life_lock = threading.RLock()
        if reconcile and getattr(self, "_to_adopt", None):
            self._adopt_cluster_jobs(self._to_adopt)

    @property
    def cfg(self) -> JobConfig:
        """The settings in force. On a job's thread, the copy taken when its
        date was added: someone saving other settings meanwhile changes what
        later dates do, never a date already in line or running."""
        return getattr(self._job_cfg, "cfg", None) or self._cfg

    @cfg.setter
    def cfg(self, value: JobConfig) -> None:
        self._cfg = value

    def with_cfg(self, cfg: Optional[JobConfig], fn: Callable, *args):
        """Call ``fn`` with ``cfg`` as this thread's settings."""
        self._job_cfg.cfg = cfg
        try:
            return fn(*args)
        finally:
            self._job_cfg.cfg = None

    @staticmethod
    def _make_slots(cfg: JobConfig) -> dict[str, threading.Semaphore]:
        sizes = {
            # On the cluster, Slurm decides where; this caps how many dates
            # are handed to it at once.
            JOB_NETWORK: max(1, cfg.slurm_max_jobs if cfg.on_cluster(JOB_NETWORK)
                             else cfg.max_concurrent_network),
            JOB_ACTIVITY: max(1, cfg.max_concurrent_activity),
            # One Nextflow date at a time; its wells, nextflow_max_jobs at once.
            JOB_NEXTFLOW: 1,
            # One custom date at a time too; its wells share the towers with Nextflow's.
            JOB_CUSTOM: 1,
            # One axonal tracking date at a time; its wells, axon_max_jobs at once.
            JOB_AXON: 1,
            # One date per sorter at a time; its wells, sorting_max_jobs at once.
            JOB_KILOSORT: 1,
            JOB_LUPIN: 1,
        }
        slots = {}
        for job, n in sizes.items():
            slots[job] = threading.Semaphore(n)
            slots[job].size = n           # how many slots_in_use() counts from
        return slots

    def apply_config(self, cfg: JobConfig) -> None:
        """Take new settings without stopping anything.

        Dates already in line or running keep the settings they were added
        with; the scan loop and dates added from now on use these. The caller
        refuses a change to SHARED_SETTINGS while anything is in line or
        running, so the slots can be sized again here when they change.
        """
        with self._life_lock:
            resize = any(getattr(cfg, f) != getattr(self._cfg, f) for f in self.SHARED_SETTINGS)
            self._cfg = cfg
            if resize:
                self._slots = self._make_slots(cfg)
            # Worked out from the old settings: which analyses a folder
            # offers, the folders found, whether the pipeline can run.
            self._jobs_cache.clear()
            with self._cand_lock:
                self._cand_cache = None
            self._preflight = None

    def _settings_snapshot(self, folder: Optional[str] = None) -> dict:
        """What a run is launched with — stored with each run in the history.
        "watch_dir" is the watched project the run's folder belongs to."""
        c = self.cfg
        entry = c.watch_for(folder) if folder else None
        return {
            "watch_dir": entry["path"] if entry else (str(Path(folder).parent) if folder else ""),
            "output_dir": c.output_dir,
            "nextflow_ks4_batch_size": c.nextflow_ks4_batch_size,
            "nextflow_only_units": c.nextflow_only_units,
            "run_network": c.run_network, "run_activity": c.run_activity,
            "spike_sorting": not c.driver_options.get("skip_spikesorting"),
            "kilosort_dup_fix_ms": c.kilosort_dup_fix_ms,
            "nwb_convert": c.nwb_convert, "nwb_compression": c.nwb_compression,
            "stage_locally": c.stage_locally, "scratch_dir": c.scratch_dir,
            "copy_input_first": c.copy_input_first,
            "max_concurrent_network": c.max_concurrent_network,
            "max_concurrent_activity": c.max_concurrent_activity,
            "driver_options": {k: v for k, v in c.driver_options.items()
                               if v not in (None, False, "")},
        }

    # -- lifecycle ---------------------------------------------------------- #
    IN_FLIGHT = ("detected", "dispatched", "queued", "running")

    def _stop_leftover_jobs(self) -> None:
        """End analyses a previous run of this server left running (see
        memguard.stop_orphans). Once per process: a settings save builds a new
        Watcher, and by then any job in its own scope is this process's own."""
        global _LEFTOVERS_CHECKED
        if _LEFTOVERS_CHECKED:
            return
        _LEFTOVERS_CHECKED = True
        try:
            stopped = memguard.stop_orphans(memguard.own_service_unit())
        except Exception:  # noqa: BLE001 — never block the server from starting
            LOG.exception("Could not check for analyses left by a previous server")
            return
        if stopped:
            LOG.warning("Stopped %d analysis job(s) left running by the previous server "
                        "(restarted with systemctl restart): %s", len(stopped), ", ".join(stopped))

    def _reconcile_state(self) -> None:
        """Retire statuses left mid-flight by a previous process.

        The state file outlives the process, but the threads that owned those
        jobs do not. After a restart an entry still reading "running" holds no
        slot and has no worker, yet it counts as claimed — so nothing is ever
        dispatched for that folder again and the UI shows work that is not
        happening. Mark them interrupted so they can simply be re-queued.
        """
        stale = [(k, e) for k, e in self.state.all().items()
                 if e.get("status") in self.IN_FLIGHT]
        # A job handed to the cluster outlives this process: follow it again
        # (started at the end of __init__) instead of running it twice.
        on_cluster = lambda e: bool((e.get("slurm_job_id") and e.get("slurm_token")) or any(
            u.get("job_id") for u in (e.get("nf_units") or {}).values()))
        self._to_adopt = [(k, e) for k, e in stale if on_cluster(e)]
        stale = [(k, e) for k, e in stale if not on_cluster(e)]
        # What this start cut short, for resume_interrupted. Runs interrupted
        # by an earlier restart and left so are not this start's to resume.
        self._cut_by_restart = [k for k, _ in stale]
        for key, entry in stale:
            # "interrupted", not "failed". A failed job is one the pipeline
            # rejected and re-running it unchanged would fail again, so failure
            # counts as claimed and the scan loop leaves it alone. This job was
            # simply cut short by a restart — the right thing is to run it
            # again, and the pipeline's own checkpoints mean finished wells are
            # skipped, so doing so is cheap. Marking these failed meant every
            # restart silently stalled the queue until someone noticed and
            # cleared them by hand.
            self.state.update(
                key, status="interrupted", completed_at=_now(), detail=None,
                error="interrupted — the server restarted while this job was "
                      "in flight; it will be picked up again on the next scan")
        if stale:
            LOG.warning("Retired %d job(s) left in flight by a previous run: %s",
                        len(stale),
                        ", ".join(sorted({e.get("run") or k for k, e in stale})))

    # Commands that mean "the pipeline is running", whoever started it.
    PIPELINE_MARKERS = ("run_pipeline_driver.py", "mea_analysis_routine.py")

    def find_foreign_pipelines(self) -> list[dict]:
        """Pipeline processes this server did not start.

        A driver outlives its server: killing the parent leaves the per-well
        subprocesses running, reparented to init. They keep writing into the
        output tree, so when a fresh server queues the same folder, two
        processes create and delete the same sorter_output — which is how 13
        wells were lost before. State reconciliation retires the *records* of
        those jobs; it cannot see the processes.

        Reported, never killed: a long sort is expensive to throw away, and a
        process matching these names might belong to a colleague running the
        pipeline by hand. The operator decides.
        """
        try:
            proc = subprocess.run(["ps", "-eo", "pid,ppid,etime,args"],
                                  capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            LOG.debug("Could not list processes (%s)", exc)
            return []

        # Ancestry, not just the direct parent. Preprocessing runs with
        # n_jobs=16, so one well shows as seventeen processes whose parent is
        # the well, whose parent is the driver, which is the only pid we
        # recorded. Comparing parents alone reported sixteen healthy workers as
        # strays and told the operator to kill them.
        parents: dict[int, int] = {}
        rows: list[tuple[int, int, str, str]] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.split(None, 3)
            if len(parts) < 4:
                continue
            try:
                parents[int(parts[0])] = int(parts[1])
            except ValueError:
                continue

        with self._active_lock:
            mine = {os.getpid(), *self._own_pids}

        def descends_from_us(pid: int) -> bool:
            seen = set()
            while pid and pid not in seen:
                if pid in mine:
                    return True
                seen.add(pid)
                pid = parents.get(pid, 0)
            return False

        out: list[dict] = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.split(None, 3)
            if len(parts) < 4:
                continue
            pid, ppid, etime, args = parts
            # A Python interpreter actually running one of these scripts —
            # not merely a command line that mentions one. Matching on the
            # text alone flagged "grep run_pipeline_driver.py", an editor with
            # the file open, and a shell whose arguments quoted the path. Each
            # would have told the operator to kill the wrong process, which is
            # worse than missing a stray.
            tokens = args.split()
            if not tokens or "python" not in tokens[0].rsplit("/", 1)[-1]:
                continue
            if not any(tok == m or tok.endswith("/" + m)
                       for tok in tokens[1:] for m in self.PIPELINE_MARKERS):
                continue
            try:
                pid_i, ppid_i = int(pid), int(ppid)
            except ValueError:
                continue
            if descends_from_us(pid_i):
                continue
            out.append({"pid": pid_i, "ppid": ppid_i, "elapsed": etime,
                        "cmd": args[:300]})
        return out

    def warn_about_foreign_pipelines(self) -> list[dict]:
        found = self.find_foreign_pipelines()
        if found:
            # One well runs sixteen preprocessing workers with identical
            # command lines. Listing all seventeen buries the one line that
            # says which recording is affected, so workers are counted under
            # the process that owns them.
            pids = {p["pid"] for p in found}
            roots = [p for p in found if p["ppid"] not in pids]
            kids: dict[int, int] = {}
            for p in found:
                if p["ppid"] in pids:
                    kids[p["ppid"]] = kids.get(p["ppid"], 0) + 1

            LOG.warning("=" * 70)
            LOG.warning("%d pipeline process(es) are running that this server did "
                        "not start, in %d job(s):", len(found), len(roots))
            for p in roots:
                extra = kids.get(p["pid"], 0)
                LOG.warning("  pid %s (running %s)%s", p["pid"], p["elapsed"],
                            f" + {extra} worker(s)" if extra else "")
                LOG.warning("    %s", p["cmd"])
            LOG.warning("These are usually left over from a previous server. They "
                        "keep writing to the output folder, so if this server "
                        "queues the same recording, both will write to the same "
                        "well and the run will fail.")
            LOG.warning("Check them, and if they are leftovers:  kill %s",
                        " ".join(str(p["pid"]) for p in found))
            LOG.warning("=" * 70)
        return found

    def place_report_instructions(self) -> Optional[Path]:
        """Put the AI report kit into the current output folder.

        Writes AI_REPORT_INSTRUCTIONS.md (no paths in it) and report_tools/:
        make_report, a launcher with this machine's Python and report script,
        and skills.md. The output folder changes between runs, so this happens
        every time watching starts or dates are queued. Files are rewritten only
        when they differ. Never written inside the input folder; never fails
        the caller.
        """
        out = self.cfg.output_dir
        if not out or not REPORT_INSTRUCTIONS.is_file():
            return None
        try:
            root = Path(out)
            if any(path_is_within(root, r) for r in self.cfg.input_roots()):
                return None                      # the input folders are read-only
            tools = root / "report_tools"
            tools.mkdir(parents=True, exist_ok=True)
            script = REPORT_INSTRUCTIONS.parent.parent / "report" / "make_report.py"
            files = {
                root / REPORT_INSTRUCTIONS.name: REPORT_INSTRUCTIONS.read_text(),
                tools / "skills.md": (REPORT_INSTRUCTIONS.parent / "skills.md").read_text(),
                tools / "make_report": (
                    "#!/bin/sh\n"
                    "# Written by Orchestration-MEA: runs the lab's standard MEA report with\n"
                    "# the Python that has its libraries. See AI_REPORT_INSTRUCTIONS.md.\n"
                    # The server that analysed these results, so the report
                    # checks with it whether a date has finished.
                    + (f'export MEA_STATUS_URL="${{MEA_STATUS_URL:-{os.environ["MEA_STATUS_URL"]}}}"\n'
                       if os.environ.get("MEA_STATUS_URL") else "")
                    + f'exec "{self.cfg.resolve_driver_python()}" "{script}" "$@"\n'),
            }
            for dest, text in files.items():
                if not dest.exists() or dest.read_text() != text:
                    dest.write_text(text)
                    LOG.info("Report kit for AI: wrote %s", dest)
            (tools / "make_report").chmod(0o755)
            return root / REPORT_INSTRUCTIONS.name
        except OSError as exc:
            LOG.warning("Could not write the report kit into %s (%s)", out, exc)
            return None

    def start(self, hold_interrupted: bool = False, user: Optional[dict] = None) -> None:
        with self._life_lock:
            self._start(hold_interrupted, user)

    def _start(self, hold_interrupted: bool, user: Optional[dict]) -> None:
        if self.is_running:
            return
        self.watch_owner = user
        if hold_interrupted:
            interrupted = self.resumable()
            if interrupted:
                self.hold(interrupted)
        self.place_report_instructions()
        # Before anything is dispatched, while there is still time to act.
        self.warn_about_foreign_pipelines()
        self._stop.clear()
        self._halt.clear()
        self._preflight = None
        if self.cfg.run_network and not self.cfg.dry_run:
            self.preflight()

        # Snapshot what is already on disk. Only these folders may skip the
        # settle window — anything arriving later could still be copying.
        self._preexisting = set()
        if self.cfg.skip_settle_for_existing:
            try:
                self._preexisting = {str(d.resolve()) for d, _ in self.scan_candidates()}
                if self._preexisting:
                    LOG.info("Settle window skipped for %d folder(s) already present: %s",
                             len(self._preexisting),
                             ", ".join(sorted(Path(p).name for p in self._preexisting)))
            except Exception:  # noqa: BLE001
                LOG.exception("Could not snapshot existing folders; all will settle normally")

        self._thread = threading.Thread(target=self._loop, name="mea-watcher", daemon=True)
        self._thread.start()
        roots = [str(r) for r in self.cfg.watched()]
        LOG.info("Watcher started on %d project(s): %s", len(roots), ", ".join(roots))
        self.on_event("started", {"watch_dirs": roots})

    def stop(self, timeout: float = 5.0) -> None:
        """Stop scanning for new folders. Queued and running jobs continue."""
        with self._life_lock:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=timeout)
        LOG.info("Watcher stopped (queued jobs continue)")
        self.on_event("stopped", {})

    def halt(self, timeout: float = 5.0) -> None:
        """Stop everything: scanning, queued jobs, and jobs already running.

        Each running job's supervisor checks ``_halt`` and kills its process
        group, so this cancels work in flight — the docstring here used to
        promise the opposite, which was true before the supervisor existed.

        Finished wells keep their checkpoints, so cancelling costs the well in
        flight and nothing more.
        """
        self._halt.set()
        self.stop(timeout)

    def cancel_all(self) -> dict:
        """Stop and cancel, for an operator who wants the machine quiet.

        Stop on its own only ends the scan loop; drivers carry on for hours
        afterwards. With no way to say "stop, and I mean it", the only
        remaining option was killing processes by hand from a terminal, which
        is how strays were created in the first place.
        """
        in_flight = [k for k, e in self.state.all().items()
                     if e.get("status") in self.IN_FLIGHT]
        LOG.warning("Cancelling: %d job(s) in flight will be stopped", len(in_flight))
        self.stop()
        for key in in_flight:
            self._cancel[key] = "stopped"
        self._cancel_batches(in_flight)
        return {"cancelled": len(in_flight), "runs": in_flight}

    HELD_DETAIL = "on hold — taken off the queue by hand"
    # A job given up because the bench is shutting down. Its record stays in
    # flight, so the next start marks it interrupted and carries it on, as
    # after a crash. Recorded as failed, it was left stopped until someone
    # noticed (two activity scans on 2026-12-10).
    CUT_BY_SHUTDOWN = "cut short by the bench shutting down"
    PREEMPTED_DETAIL = ("paused to make room for someone's date; it carries on later, "
                        "keeping the wells it finished")

    def hold(self, keys: Optional[list[str]] = None) -> dict:
        """Take runs off the queue and keep them for later.

        Waiting runs are removed from the queue and running ones are stopped;
        interrupted ones (and folders still being watched while copying) are
        simply marked. All of them become "held": nothing starts them again —
        not the scan loop, not a restart — until someone resumes them, which
        is queueing the folder again. Finished runs are not touched.

        Stopping a running job costs only the well in flight: finished wells
        keep their checkpoints and are skipped when the date is resumed.
        """
        entries = self.state.all()
        targets = list(entries) if keys is None else [k for k in keys if k in entries]
        stopping, removed, held = [], [], []
        for key in targets:
            status = entries[key].get("status")
            if status == "running":
                self._cancel[key] = "held"
                stopping.append(key)
            elif status in ("dispatched", "queued"):
                self._cancel[key] = "held"
                removed.append(key)
            elif status in ("interrupted", "waiting", "preempted"):
                self.state.update(key, status="held", completed_at=_now(),
                                  detail=self.HELD_DETAIL, error=None)
                held.append(key)
        self._cancel_batches(stopping + removed)
        if stopping or removed or held:
            LOG.warning("Put on hold: %d running job(s) stopping, %d taken out of the "
                        "queue, %d interrupted or waiting", len(stopping), len(removed),
                        len(held))
        return {"stopping": stopping, "removed": removed, "held": held}

    def reset_queue(self) -> dict:
        """Clear the queue: stop watching, and put every unfinished run on hold.

        For when the plan changes — for example to run only the activity scan.
        Running analyses are stopped too. Finished results stay as they are,
        and held dates can be resumed one by one later.
        """
        with self._life_lock:
            was_watching = self.is_running
            if was_watching:
                self.stop()
        result = self.hold()
        return {**result, "paused_watching": was_watching}

    def _cancel_batches(self, keys: list[str]) -> None:
        """A batch with a cancelled run must not build its report when it ends:
        it would describe a date that was not analysed to the end."""
        keys = set(keys)
        with self._batch_lock:
            for batch in self._batches.values():
                if not batch["finished"] and batch["pending"] & keys:
                    batch["cancelled"] = True

    def resume_interrupted(self, report: Optional[Callable[[dict], None]] = None) -> list[dict]:
        """Put people's runs that this start cut short back in line, as Resume
        does (finished wells are kept): each for whoever started it, with its
        priority, in the order they were sent. An old project's run is left
        to the Master Sheet, which carries it on itself.

        Each batch is reported with `report` when it ends, if it was to be
        reported before the restart (a date the scan loop found: if reports
        are made automatically). Carried on without it, a run cut by a restart
        never got its report."""
        cut = set(getattr(self, "_cut_by_restart", ()))
        groups: dict[tuple, dict[str, set]] = {}
        everything = self.state.all()
        entries = sorted(everything.items(), key=lambda kv: kv[1].get("dispatched_at") or "")
        carried = set()
        for key, e in entries:
            if key not in cut or e.get("status") != "interrupted" or e.get("backfill"):
                continue
            reported = bool(e.get("batch_report") if e.get("batch") else self.cfg.auto_handoff)
            who = (e.get("started_by") or "", e.get("started_by_email") or "",
                   bool(e.get("priority")), e.get("batch"), reported)
            folder, job = key.rsplit("::", 1)
            carried.add(key)
            groups.setdefault(who, {}).setdefault(folder, set()).add(job)
        answers = []
        for (name, email, priority, batch, reported), folders in groups.items():
            # The batch's dates that ended before the restart: reported with it.
            earlier = frozenset(k for k, e in everything.items()
                                if batch and e.get("batch") == batch and k not in carried
                                and e.get("status") not in self.IN_FLIGHT)
            # Each date in the lane it was cut in: a Nextflow run must not come
            # back as the Bench's own analysis, nor the other way round.
            # A custom pipeline carries on with the recipe it was queued with.
            lanes: dict[str, list[str]] = {}
            runs: list[tuple[str, list[str], Optional[dict]]] = []
            for folder, jobs in folders.items():
                if JOB_CUSTOM in jobs:
                    runs.append(("custom", [folder],
                                 everything.get(self.state_key(Path(folder), JOB_CUSTOM), {}).get("recipe")))
                if JOB_AXON in jobs:
                    runs.append(("axon", [folder], None))
                sorters = [j for j in SORTERS if j in jobs]
                if sorters:
                    runs.append(("sorters" if len(sorters) > 1 else sorters[0], [folder], None))
                jobs = jobs - {JOB_CUSTOM, JOB_AXON, *SORTERS}
                if not jobs:
                    continue
                lane = ("standard" if JOB_NEXTFLOW not in jobs
                        else "both" if jobs - {JOB_NEXTFLOW} else "nextflow")
                lanes.setdefault(lane, []).append(folder)
            runs[:0] = [(lane, these, None) for lane, these in lanes.items()]
            for lane, these, recipe in runs:
                res = self.queue_folders(these, user={"name": name, "email": email} if name else None,
                                         priority=priority, note="carried on after the bench restarted",
                                         batch_id=batch, earlier=earlier,
                                         on_complete=report if reported else None, lane=lane,
                                         recipe=recipe)
                LOG.info("Carried on after the restart%s: %s", f" for {name}" if name else "",
                         ", ".join(sorted({q["name"] for q in res["queued"]})) or "nothing")
                answers.append(res)
        return answers

    def resumable(self) -> list[str]:
        """Jobs a start would pick up again, so the UI can say so first."""
        return [k for k, e in self.state.all().items()
                if e.get("status") == "interrupted"]

    @property
    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            try:
                self.scan_once()
            except Exception:  # noqa: BLE001 — a bad scan must not kill the daemon
                LOG.exception("scan cycle failed; continuing")
            self._stop.wait(self._next_poll_delay(time.time() - started))

    def _next_poll_delay(self, last_scan_seconds: float) -> float:
        """How long to wait before scanning again.

        poll_seconds is a floor, not a promise. On the lab's NAS a full scan
        takes minutes; sleeping the configured 30s between runs meant the
        watcher spent most of its life walking the mount, which slowed the
        mount for everything else including the analysis reading from it.

        So a scan that takes longer than the poll interval earns a proportional
        rest: never more than half the time walking. A fast local disk is
        unaffected, since there the scan finishes well inside poll_seconds.
        """
        floor = max(1, self.cfg.poll_seconds)
        # Capped, because a slow scan is often a symptom rather than a cause: a
        # walk that takes 46 minutes is measuring contention with the analysis
        # jobs reading the same mount, not the size of the directory. Backing
        # off by that much would leave new folders unnoticed for the best part
        # of an hour on the strength of one bad measurement.
        delay = min(max(floor, last_scan_seconds), max(floor, self.cfg.max_poll_seconds))
        if delay > floor:
            LOG.info("Scan took %s; next scan in %s (the watch directory is "
                     "slow, so scanning backs off to leave it free)",
                     _hms(last_scan_seconds), _hms(delay))
        return delay

    # -- scanning ----------------------------------------------------------- #
    def preflight(self, force: bool = False) -> dict:
        """Verify the interpreter can actually run the pipeline, once per start.

        Without this a missing dependency surfaces inside the driver, where a
        broad `except` turns "No module named 'scipy'" into
        "No data files found" — an environment problem disguised as a data
        problem. Checking here fails the job with the real reason instead.
        """
        if self._preflight is not None and not force:
            return self._preflight

        python = self.cfg.resolve_driver_python()
        repo = Path(self.cfg.driver).parent if self.cfg.driver else None
        mods = None
        if repo and repo.is_dir():
            try:
                mods = tuple(required_imports(repo)) or None
            except Exception:  # noqa: BLE001
                mods = None
        res = check_python(python, mods) if mods else check_python(python)
        res["python"] = python

        # The driver launches every well with a bare "python3" from PATH, so
        # checking the interpreter we pass is only half the story — the wells
        # run under whatever "python3" resolves to. Test that resolution the
        # same way the children will see it, or a whole batch fails one well at
        # a time with ModuleNotFoundError while the driver still exits 0.
        if res.get("ok"):
            try:
                child = self._check_child_python(python, mods)
            except Exception:                                # noqa: BLE001
                # A broken check must not stop the watcher starting; the run
                # log's banner still records what actually ran.
                LOG.warning("Could not check the child interpreter", exc_info=True)
                child = None
            if child and not child.get("ok"):
                res = {**res, **child, "ok": False, "python": python}
        self._preflight = res

        if res.get("ok"):
            LOG.info("Pipeline interpreter OK: %s (%d dependencies present)",
                     python, len(res.get("modules") or {}))
        else:
            LOG.error("Pipeline interpreter cannot run the analysis: %s", python)
            if res.get("missing"):
                LOG.error("  missing: %s", ", ".join(res["missing"]))
                LOG.error("  install them there, or set the pipeline interpreter in the UI")
            elif res.get("error"):
                LOG.error("  %s", res["error"])
        return res

    def jobs_for(self, run_dir: Path, max_age: float = LISTING_TTL_SECONDS) -> list[str]:
        """Which enabled analyses actually have data in this folder.

        One walk, not one per job. Each recording folder holds gigabytes over a
        network mount, and asking find_recordings() per job walked the same
        tree twice to answer two questions that a single listing answers — 116
        recursive walks for a 58-folder input directory, when 58 will do.
        """
        enabled = list(self.cfg.enabled_jobs())
        if not enabled:
            return []
        found = list_h5(Path(run_dir), self.cfg.h5_glob, max_age=max_age)
        if not found:
            return []
        jobs = []
        for job in enabled:
            sub = self.cfg.subfolder_for(job)
            if not sub or any(sub in p.parts for p in found):
                jobs.append(job)
        return jobs

    def scan_candidates(self, max_age: Optional[float] = None
                        ) -> list[tuple[Path, list[str]]]:
        """Run folders with the analyses that apply to each.

        Returns the job list alongside the folder so callers do not have to call
        ``jobs_for`` again — each call walks the tree with ``rglob``, which is
        expensive on multi-GB folders and was previously done twice per poll.

        The result is cached, because this walks the entire dataset. The UI
        polls /api/status every two seconds, and that endpoint asked for the
        candidate list on each poll: a full recursive walk of every recording
        folder on a network mount, every two seconds, which is why the UI fell
        behind the data it was displaying. Nothing here changes faster than a
        folder being copied in, so serving a slightly stale list costs nothing
        and the scan loop refreshes it anyway.

        ``max_age=0`` forces a fresh walk — the scan loop uses that, since it
        is what decides whether to dispatch.
        """
        ttl = self.cfg.poll_seconds if max_age is None else max_age
        with self._cand_lock:
            cached = self._cand_cache
            if cached and ttl and (time.time() - cached[0]) < ttl:
                return list(cached[1])

        # One walk at a time. This takes five minutes on the lab's NAS, and two
        # of them running together — the scan loop's forced walk and a
        # background refresh — only made each slower. The second caller waits
        # for the first and takes its result.
        with self._walk_lock:
            with self._cand_lock:
                cached = self._cand_cache
            if cached and ttl and (time.time() - cached[0]) < ttl:
                return list(cached[1])
            return self._walk_now()

    def _settled_jobs(self, child: Path) -> Optional[list[str]]:
        """A folder's job list, if we can answer without walking it again.

        Once every job a folder offers has been claimed, walking it again
        discovers nothing — the recordings it holds are the ones we already
        dispatched. That matters here because the deep walk competes with the
        analysis for the same network mount: overnight, a scan of 12 folders
        went from 8 seconds while idle to 46 minutes while Kilosort was reading,
        and the scanning starved the very jobs it was scanning for.

        Returns None when the folder must be walked — unknown, or still has
        unclaimed work, so a recording that finished copying can be picked up.
        """
        known = self._jobs_cache.get(str(child))
        if known is None:
            return None
        resolved = child.resolve()
        if all(self.state.is_claimed(self.state_key(resolved, j)) for j in known):
            return known
        return None

    def _walk_now(self) -> list[tuple[Path, list[str]]]:
        found: list[tuple[Path, list[str]]] = []
        checked: dict[str, str] = {}
        for root in self.cfg.watched():
            if not root.is_dir():
                continue
            started = time.time()
            walked, before = 0, len(found)
            for child in sorted(root.iterdir()):
                if not child.is_dir():
                    continue
                jobs = self._settled_jobs(child)
                if jobs is None:
                    jobs = self.jobs_for(child)
                    self._jobs_cache[str(child)] = jobs
                    walked += 1
                if jobs:
                    found.append((child, jobs))
            checked[str(root)] = _now()
            elapsed = time.time() - started
            # A scan that deep-read nothing is the healthy steady state, and
            # calling five seconds of it "slow" at WARNING level buried the
            # real problems in the log. Warn only when the scan actually went
            # to the filesystem and took long enough to matter.
            if walked and elapsed > 30:
                LOG.warning("Scanning %s took %s — %d of %d folder(s) needed a "
                            "full read; the watch directory is slow",
                            root, _hms(elapsed), walked, len(found) - before)
            elif elapsed > 5:
                LOG.debug("Scanned %s in %s (%d of %d folder(s) read)",
                          root, _hms(elapsed), walked, len(found) - before)

        with self._cand_lock:
            self._cand_cache = (time.time(), list(found))
            self._checked_at.update(checked)
        return found

    def forget_candidates(self) -> None:
        """Drop the cached folder list, after the watched projects changed."""
        with self._cand_lock:
            self._cand_cache = None

    def _project_owner(self, run_dir: Path) -> Optional[dict]:
        """Who added the watched project this folder belongs to."""
        e = self.cfg.watch_for(run_dir)
        if e and e.get("added_by"):
            return {"name": e["added_by"], "email": e.get("added_by_email") or ""}
        return None

    def projects_status(self) -> list[dict]:
        """Each watched project with what is happening in it, for the page.

        From the state file and the cached folder list only: this is part of
        /api/status, polled every few seconds, and must never walk the NAS.
        """
        with self._cand_lock:
            cached = self._cand_cache
            checked = dict(self._checked_at)
        found = [d for d, _ in cached[1]] if cached else None
        entries = self.state.all()

        # By text, not path_is_within: that resolves every path, and on the
        # NAS each resolve is a round trip. State keys are resolved already.
        def under(p: str, root: str) -> bool:
            return p == root or p.startswith(root.rstrip("/") + "/")

        out = []
        for e in list(self.cfg.watch_dirs):
            root = e["path"]
            try:
                real = str(Path(root).resolve())
            except OSError:
                real = root
            counts: dict[str, int] = {}
            dates: set[str] = set()
            for key, st in entries.items():
                folder = key.split("::")[0]
                if under(folder, real) or under(folder, root):
                    dates.add(folder)
                    s = st.get("status") or "unknown"
                    counts[s] = counts.get(s, 0) + 1
            out.append({
                **e, "name": Path(root).name,
                "exists": Path(root).is_dir(),
                "dates_found": (None if found is None else
                                sum(1 for d in found if under(str(d), root))),
                "dates_tracked": len(dates),
                "counts": counts,
                "last_checked": checked.get(root),
            })
        return out

    def candidate_runs(self) -> Optional[list[Path]]:
        """Folders the watcher would consider, or None while unknown.

        This is called by /api/status, which the UI polls every two seconds, so
        it never walks the tree itself. Walking a 58-folder input directory on
        a network mount takes over a minute; doing that inside the request
        handler meant each poll started a walk that outlived the poll interval,
        the server's thread pool filled with them, and the UI stopped updating
        entirely — which looks exactly like a hung back end.

        So: serve what the scan loop last cached, and if nothing is cached yet,
        refresh once in the background and answer None. None means "still
        looking", which the UI can say honestly; an empty list would claim
        there is nothing there.
        """
        with self._cand_lock:
            cached = self._cand_cache
            starting = self._cand_refreshing
            if cached is None and not starting:
                self._cand_refreshing = True
        if cached is not None:
            return [d for d, _ in cached[1]]
        if not starting:
            threading.Thread(target=self._refresh_candidates,
                             name="candidate-scan", daemon=True).start()
        return None

    def _refresh_candidates(self) -> None:
        try:
            self.scan_candidates(max_age=0)
        except Exception:                                   # noqa: BLE001
            LOG.exception("Background scan of the watched projects failed")
        finally:
            with self._cand_lock:
                self._cand_refreshing = False

    @staticmethod
    def state_key(run_dir: Path, job: str) -> str:
        """Each analysis is tracked independently for the same folder."""
        return f"{run_dir}::{job}"

    def scan_once(self) -> None:
        # Forced fresh: this is the call that decides whether to dispatch, so
        # it must see the directory as it is now, not as it was a poll ago.
        for run_dir, jobs in self.scan_candidates(max_age=0):
            resolved = run_dir.resolve()
            pending = [j for j in jobs
                       if not self.state.is_claimed(self.state_key(resolved, j))]
            if not pending:
                continue

            # Quiescence is a property of the folder, so it is computed once and
            # shared. The completion marker is per assay, so it is checked per
            # job — one analysis must never gate the other.
            ready, detail = self._check_ready(run_dir, str(resolved), jobs)
            for job in pending:
                key = self.state_key(resolved, job)
                if not self.marker_ok(run_dir, job):
                    self.state.update(
                        key, status="waiting", job=job, run=run_dir.name,
                        detail=f"waiting for MaxWell 'finished' marker in "
                               f"{self.cfg.subfolder_for(job)}",
                        last_seen=_now())
                elif ready:
                    with self._queue_lock:
                        if not self.state.is_claimed(key):
                            self.dispatch(run_dir, job, detail=detail)
                else:
                    self.state.update(key, status="waiting", detail=detail,
                                      job=job, run=run_dir.name, last_seen=_now())

    def marker_ok(self, run_dir: Path, job: str) -> bool:
        """Whether *this analysis's* assay folder is marked complete.

        Checked per job, never across jobs: an ActivityScan without a finished
        marker must not hold back the Network analysis, or vice versa. The two
        analyses are independent and a missing marker in one assay says nothing
        about the other.
        """
        if not self.cfg.require_finished_marker:
            return True
        return has_finished_marker(run_dir, self.cfg.h5_glob, self.cfg.subfolder_for(job))

    def _check_ready(self, run_dir: Path, key: str,
                     jobs: Optional[list[str]] = None) -> tuple[bool, str]:
        """Folder-level quiescence check (never blocks).

        Only about whether the folder has stopped changing — that is a property
        of the folder and is shared by both analyses. Per-job marker checks are
        handled separately by ``marker_ok``.
        """
        # Operator asserted this folder was already fully copied before watching
        # started, so there is nothing to wait for.
        if key in getattr(self, "_preexisting", ()):
            fp = folder_fingerprint(run_dir)
            gb = fp[1] / 1e9 if fp[1] > 0 else 0
            return True, f"already present at start ({fp[0]} files, {gb:.1f} GB)"

        now = time.time()
        current = folder_fingerprint(run_dir)
        previous = self._prints.get(key)

        # First sighting: record the fingerprint and start the clock.
        if previous is None:
            self._prints[key] = (current, now)
            return False, "observing — first fingerprint taken"

        prev_print, prev_at = previous

        # Anything changed => still copying; restart the settle clock.
        if current != prev_print:
            self._prints[key] = (current, now)
            gb = current[1] / 1e9 if current[1] > 0 else 0
            return False, f"still copying ({current[0]} files, {gb:.1f} GB)"

        # Unchanged: deliberately keep the ORIGINAL observation time so the
        # settle window actually elapses across polls.
        elapsed = now - prev_at
        if elapsed < self.cfg.settle_seconds:
            remaining = int(self.cfg.settle_seconds - elapsed)
            return False, f"stable, settling ({remaining}s remaining)"

        gb = current[1] / 1e9
        return True, f"complete ({current[0]} files, {gb:.1f} GB, stable {int(elapsed)}s)"

    # -- dispatch ----------------------------------------------------------- #
    def build_command(self, run_dir: Path, job: str = JOB_NETWORK,
                      recipe: Optional[dict] = None) -> list[str]:
        """Build the command for one analysis of a completed run folder."""
        if job == JOB_ACTIVITY:
            return self._build_activity_command(run_dir)
        if job == JOB_CUSTOM:
            # For the record: each well's cluster job (custom_lane.py) is
            # written when the date is sent.
            recipe = recipe or {}
            return ["custom-pipeline", recipe.get("name") or "?", recipe.get("summary") or "",
                    str(run_dir)]
        if job == JOB_AXON:
            return ["axon_recon.py", "prepare, sort, recover", str(run_dir)]
        if job in SORTERS:
            return ["sort_well.py", sorter_lane.LABEL[job], *sorter_lane.mea_args(self.cfg.driver_options),
                    str(run_dir)]
        if job == JOB_NEXTFLOW:
            # What the cluster job runs (nextflow_lane.py), for the record: the
            # job itself is written when the date is sent.
            repo = Path(self.cfg.nextflow_root) / "MEA-ephys-pipeline_UCD"
            return ["nextflow", "run", str(repo / "pipeline" / "main_stages.nf"), "--stage", "all",
                    *self.cfg.nextflow_stage_args, str(run_dir)]
        return self._build_network_command(run_dir)

    def _build_network_command(self, run_dir: Path) -> list[str]:
        """Spike-sorting pipeline (``run_pipeline_driver.py``).

        Prefer **directory mode**: the driver then discovers every qualifying
        recording (and every recording x well inside each file) itself, and
        applies its own ``Network`` filter. Passing a single file would analyze
        just that one recording.

        Fall back to single-file mode for flattened layouts, where no recording
        sits under the assay subfolder and directory mode would find nothing.
        """
        if self.cfg.nwb_convert:
            return self._build_nwb_network_command(run_dir)
        qualifying = find_recordings(run_dir, self.cfg.h5_glob, self.cfg.assay_subfolder)
        if qualifying:
            target = str(run_dir)
        else:
            recording = find_recording(run_dir, self.cfg.h5_glob, self.cfg.assay_subfolder)
            target = str(recording) if recording else str(run_dir)
        return [self.cfg.resolve_driver_python(), str(self.cfg.driver), target,
                *build_driver_args(self.cfg.driver_options)]

    def _build_nwb_network_command(self, run_dir: Path) -> list[str]:
        """Convert to NWB, then analyse from it (orchestration/nwb/nwb_job.py).

        --output-dir is passed as its own argument so local staging can swap it
        for scratch; the NWB files go to --nwb-root on the output disk directly.
        """
        script = Path(__file__).resolve().parent / "nwb" / "nwb_job.py"
        return [self.cfg.python, str(script), str(run_dir),
                "--output-dir", str(self.cfg.output_dir),
                "--nwb-root", str(self.cfg.nwb_root_for(run_dir)),
                "--nwb-python", self.cfg.resolve_nwb_python(),
                "--mea-python", self.cfg.resolve_driver_python(),
                "--mea-repo", str(Path(self.cfg.driver).parent),
                "--scratch", str(self._scratch_root()),
                "--compression", self.cfg.nwb_compression,
                "--assay-subfolder", self.cfg.assay_subfolder or "Network",
                "--driver-options", json.dumps({k: v for k, v in self.cfg.driver_options.items()
                                                if k != "output_dir"})]

    def _build_activity_command(self, run_dir: Path) -> list[str]:
        """Whole-array activity extraction (``activity_scan.py``).

        Deliberately independent of the spike-sorting pipeline: its own script,
        its own output directory, no GPU, and no shared state.
        """
        cmd = [self.cfg.python, str(ACTIVITY_SCRIPT), str(run_dir),
               "--assay-subfolder", self.cfg.activity_subfolder,
               "--active-hz", str(self.cfg.activity_active_hz)]
        out = self.cfg.activity_out_for(run_dir)
        if out:
            cmd += ["--output-dir", out]
        if not self.cfg.activity_figures:
            cmd.append("--no-figures")

        # Overlay which electrodes the Network recording kept — the
        # selection-bias view. Each scan is matched to the Network recording on
        # its own chip; passing one file for the whole folder compared every
        # chip with the first chip's selection.
        net = find_recordings(run_dir, self.cfg.h5_glob, self.cfg.assay_subfolder)
        if net and self.cfg.assay_subfolder:
            cmd += ["--selection-auto", "--network-subfolder", self.cfg.assay_subfolder]
        return cmd

    @staticmethod
    def _who(user: Optional[dict]) -> dict:
        """State fields naming the person who started a run."""
        if not user:
            return {}
        return {"started_by": user.get("name"), "started_by_email": user.get("email")}

    def dispatch(self, run_dir: Path, job: str = JOB_NETWORK, detail: str = "",
                 user: Optional[dict] = None, priority: bool = False,
                 redo: bool = False, backfill: bool = False,
                 batch: Optional[str] = None, batch_report: bool = False,
                 recipe: Optional[dict] = None) -> None:
        """Start one analysis of one folder. `user` started it by hand; a
        date the scan loop found is started by whoever is watching. `redo`:
        every well from the beginning, not only the ones not finished yet.
        `backfill`: an old project from the master sheet, behind everyone.
        `batch`: the batch it was queued in, and `batch_report` whether that
        batch is reported, kept with it so that a restart can carry the batch
        on (resume_interrupted). `recipe`: a custom pipeline's, as saved when
        the date was queued."""
        # The settings this date runs with, whatever is saved after this.
        own_cfg = copy.deepcopy(self.cfg)
        key = self.state_key(run_dir.resolve(), job)
        label = JOB_LABELS.get(job, job)
        if job in WELL_JOBS:
            # Validate before creating even the log beside the results.
            dest = Path(own_cfg.result_dir_for(run_dir, job) or ".")
            if job == JOB_NEXTFLOW:
                problems = own_cfg.nextflow_problems()
            elif job == JOB_AXON:
                problems = own_cfg.axon_problems()
            elif job in SORTERS:
                problems = own_cfg.sorting_problems((job,))
            else:
                problems = (own_cfg.custom_problems(recipe) if recipe
                            else ["No custom pipeline was chosen for this date."])
            if backfill or own_cfg.unsafe_nextflow_output(dest) or path_is_within(dest, run_dir.parent):
                problems.append(f"{label} needs a manually selected date and a separate results folder.")
            if problems:
                self._fail_before_start(run_dir, job, key, " ".join(problems))
                return
        if job == JOB_CUSTOM:
            recipe = recipes.snapshot(recipe)
            label = f"{label}: {recipe.get('name')}"
        # A redo cut short by a restart or a hold is still a redo when it is
        # picked up again; otherwise its finished wells would be kept.
        prev = self.state.get(key)
        redo = job == JOB_NETWORK and (redo or bool(
            prev.get("redo") and prev.get("status") in ("interrupted", "held")))
        if redo:
            # The pipeline's own --force-restart, for this date only.
            # well_gate.py stands aside for it.
            own_cfg.driver_options = {**own_cfg.driver_options, "force_restart": True}
        backfill = backfill and not priority
        if backfill:
            # Old projects always run spike detection only, cleaning up as
            # they go, whatever the Settings page says.
            own_cfg.driver_options = {**own_cfg.driver_options, "skip_spikesorting": True,
                                      "clean_up": True, "force_restart": False}
        who = self._who(user or self._project_owner(run_dir) or self.watch_owner)

        # Do not spend a dispatch on an interpreter that cannot import the
        # pipeline — the driver would fail confusingly rather than clearly.
        if job == JOB_NETWORK and not self.cfg.dry_run:
            pre = self.preflight()
            if not pre.get("ok"):
                missing = ", ".join(pre.get("missing") or []) or pre.get("error", "unknown")
                msg = (f"pipeline interpreter is missing: {missing} "
                       f"({pre.get('python')})")
                LOG.error("%s [%s] not started — %s", run_dir.name, label, msg)
                self.state.update(key, status="failed", job=job, job_label=label,
                                  run=run_dir.name, completed_at=_now(),
                                  detail="environment problem, not a data problem",
                                  error=msg, **who)
                self.on_event("failed", {"run": run_dir.name, "job": job, "error": msg})
                self._ended_early(key)
                return
        cmd = (self.with_cfg(own_cfg, self.build_command, run_dir, job) if redo or backfill
               else self.build_command(run_dir, job, recipe) if job == JOB_CUSTOM
               else self.build_command(run_dir, job))
        printable = " ".join(shlex.quote(c) for c in cmd)
        LOG.info("Dispatching %s [%s]:\n    %s", run_dir.name, label, printable)

        common = {"job": job, "job_label": label, "run": run_dir.name,
                  "command": printable, "detail": detail, "priority": bool(priority),
                  "redo": redo, "backfill": backfill, "batch": batch,
                  "batch_report": bool(batch and batch_report),
                  "output_dir": self.cfg.result_dir_for(run_dir, job),
                  "recipe": recipe if job == JOB_CUSTOM else None, **who}
        with self._line_cv:
            if priority:
                self._priority.add(key)
            else:
                self._priority.discard(key)
            if backfill:
                self._backfill.add(key)
            else:
                self._backfill.discard(key)

        if self.cfg.dry_run:
            self.state.update(key, status="detected", detected_at=_now(), **{
                **common, "detail": f"dry run — {detail}" if detail else "dry run"})
            self.on_event("detected", {"run": run_dir.name, "job": job, "command": printable})
            self._ended_early(key)
            return

        log_path = self._log_path_for(run_dir, job)
        # A cancellation is for the run that was in flight when it was asked
        # for, never for a later one of the same folder.
        self._cancel.pop(key, None)
        # A previous run's cluster job is not this run's: a restart would
        # otherwise follow the old job again.
        # Nor is the last run's outcome: a run carried on after a restart went
        # on showing "interrupted — …" as what went wrong, and a finish time.
        self.state.update(key, status="dispatched", dispatched_at=_now(),
                          error=None, completed_at=None, returncode=None, duration_s=None,
                          log=str(log_path), slurm_job_id=None, slurm_token=None,
                          slurm_log=None, slurm_out=None, slurm_log_offset=None,
                          slurm_state=None, worker=None, cluster_part=None,
                          cluster_no_progress=None, cluster_wells_at_submit=None, nf_units=None,
                          **common)
        self.on_event("dispatched", {"run": run_dir.name, "job": job, "log": str(log_path)})

        # In line now, in the order dates are started, not when the thread
        # gets round to it.
        self._join_line(job, key)
        threading.Thread(
            target=self.with_cfg, args=(own_cfg, self._run_job, run_dir, job, key, cmd, log_path),
            name=f"mea-{job}-{run_dir.name}", daemon=True,
        ).start()

    def _analysis_python(self, cmd: list[str], job: str) -> str:
        """The interpreter that runs the analysis. On the NWB route the job's
        first program is our own job script's Python, not MEA-Analysis's."""
        if job == JOB_NETWORK and self.cfg.nwb_convert:
            return self.cfg.resolve_driver_python()
        return cmd[0] if cmd else ""

    def _env_banner(self, cmd: list[str], env: dict, interp: str = "",
                    job: str = JOB_NETWORK) -> list[str]:
        """What will actually run, resolved — written at the top of each log."""
        out = [f"# {_now()}  {JOB_LABELS.get(job, job)}".rstrip(),
               f"# driver interpreter : {interp or (cmd[0] if cmd else '?')}"]
        try:
            which = subprocess.run(["bash", "-lc", "command -v python3"], env=env,
                                   capture_output=True, text=True, timeout=30)
            resolved = which.stdout.strip() or "(not found)"
        except Exception:                                   # noqa: BLE001
            resolved = "(could not resolve)"
        out.append(f"# child 'python3'   : {resolved}")
        # Only the Network pipeline needs pandas; for the activity scan a
        # "MISSING" line here would be a false alarm.
        if job != JOB_NETWORK:
            out.append("# command           : " + " ".join(shlex.quote(c) for c in cmd))
            return out
        try:
            chk = subprocess.run(["python3", "-c", "import pandas;print(pandas.__version__)"],
                                 env=env, capture_output=True, text=True, timeout=120)
            out.append("# child pandas      : " + (chk.stdout.strip() if chk.returncode == 0
                       else "MISSING — " + (chk.stderr.strip().splitlines() or ["?"])[-1]))
        except Exception as exc:                            # noqa: BLE001
            out.append(f"# child pandas      : could not check ({exc})")
        out.append("# command           : " + " ".join(shlex.quote(c) for c in cmd))
        return out

    def _check_child_python(self, interpreter: str,
                            mods: Optional[tuple] = None) -> Optional[dict]:
        """What a bare ``python3`` resolves to for the driver's subprocesses."""
        shim = self._python3_shim(interpreter)
        env = dict(os.environ)
        if shim:
            env["PATH"] = str(shim) + os.pathsep + env.get("PATH", "")
        names = list(mods or ("pandas",))[:12]
        code = "import " + ", ".join(names)
        try:
            proc = subprocess.run(["python3", "-c", code], env=env, timeout=120,
                                  capture_output=True, text=True)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"could not run python3: {exc}"}
        if proc.returncode == 0:
            return {"ok": True}
        which = subprocess.run(["bash", "-lc", "command -v python3"], env=env,
                               capture_output=True, text=True).stdout.strip()
        missing = [ln.rsplit("'", 2)[-2] for ln in proc.stderr.splitlines()
                   if "ModuleNotFoundError" in ln and "'" in ln]
        return {"ok": False,
                "missing": missing or None,
                "error": ("the wells would run under "
                          f"{which or 'an unknown python3'}, which cannot import "
                          + (", ".join(missing) if missing else "the analysis stack")
                          + " — the driver launches each well with a bare 'python3'")}

    # A driver interpreter that can see a working GPU, remembered per path so
    # the check costs one subprocess per server run rather than one per job.
    _gpu_checked: dict = {}

    def check_gpu(self, interpreter: str = "", force: bool = False) -> dict:
        """Is the GPU usable by the interpreter the driver will run under?

        Worth asking before dispatching rather than after. When the NVIDIA
        kernel module and the userspace library fall out of step — which is
        what a driver package upgrade does to a machine that has not been
        rebooted — CUDA calls do not fail cleanly. They block. Kilosort then
        sits on the GPU slot forever and the whole queue stops behind it, with
        nothing in any log to say why. Asking first turns two silent hours into
        one sentence.
        """
        interpreter = interpreter or self.cfg.driver_python or self.cfg.python
        if not force and interpreter in self._gpu_checked:
            return self._gpu_checked[interpreter]

        probe = (
            "import json, torch\n"
            "out = {'torch': torch.__version__, 'built': torch.version.cuda}\n"
            "try:\n"
            "    out['available'] = bool(torch.cuda.is_available())\n"
            "    if out['available']:\n"
            "        out['name'] = torch.cuda.get_device_name(0)\n"
            "        free, total = torch.cuda.mem_get_info(0)\n"
            "        out['free_gb'] = round(free / 2**30, 1)\n"
            "        out['total_gb'] = round(total / 2**30, 1)\n"
            "        torch.zeros(64, device='cuda').sum().item()\n"
            "        out['ok'] = True\n"
            "    else:\n"
            "        out['ok'] = False\n"
            "        out['error'] = 'torch.cuda.is_available() is False'\n"
            "except Exception as exc:\n"
            "    out['ok'] = False\n"
            "    out['error'] = f'{type(exc).__name__}: {exc}'\n"
            "print(json.dumps(out))\n"
        )
        try:
            # A hung CUDA call is the thing being tested for, so the probe must
            # have its own deadline or it hangs exactly where the driver does.
            proc = subprocess.run([interpreter, "-c", probe], timeout=90,
                                  capture_output=True, text=True)
        except subprocess.TimeoutExpired:
            res = {"ok": False, "error":
                   "the GPU did not answer within 90s. The NVIDIA kernel module "
                   "and the installed driver library are usually out of step "
                   "after an upgrade; check `nvidia-smi` and reboot the machine.",
                   "hung": True}
        except (OSError, subprocess.SubprocessError) as exc:
            res = {"ok": False, "error": f"could not run the GPU check: {exc}"}
        else:
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    res = json.loads(proc.stdout.strip().splitlines()[-1])
                except (ValueError, IndexError):
                    res = {"ok": False, "error": "the GPU check returned nothing usable"}
            else:
                tail = (proc.stderr.strip().splitlines() or ["no output"])[-1]
                res = {"ok": False, "error": f"the GPU check failed: {tail}"}

        res["interpreter"] = interpreter
        res["checked_at"] = _now()
        self._gpu_checked[interpreter] = res
        if res.get("ok"):
            LOG.info("GPU ready: %s, %.1f/%.1f GB free",
                     res.get("name", "?"), res.get("free_gb", 0), res.get("total_gb", 0))
        else:
            LOG.error("GPU not usable — %s", res.get("error"))
        return res

    def _python3_shim(self, interpreter: str) -> Optional[Path]:
        """A directory whose ``python3`` runs the interpreter we chose.

        A small exec wrapper, not a symlink. A virtualenv's own ``bin/python3``
        is itself a symlink to the system interpreter, so resolving it — or
        linking to the resolved target — steps outside the venv and loses every
        package in it. The wrapper invokes the venv's own path, which is how
        Python finds ``pyvenv.cfg`` and its site-packages.

        Created under the work directory; nothing is written near the pipeline
        or the data.
        """
        if not interpreter:
            return None
        try:
            target = Path(interpreter).expanduser()
            if not target.is_absolute():
                found = shutil.which(interpreter)
                if not found:
                    return None
                target = Path(found)
            if not target.exists():
                return None

            # One directory per interpreter. A single shared shim is unsafe:
            # network jobs use the pipeline interpreter and activity jobs use
            # this tool's own, so whichever dispatched last rewrote the file and
            # the other job's subprocesses silently got the wrong environment.
            tag = hashlib.sha1(str(target).encode()).hexdigest()[:12]
            shim_dir = self.work_dir / "pybin" / tag
            shim_dir.mkdir(parents=True, exist_ok=True)
            wrapper = shim_dir / "python3"
            # Each well the driver starts is looked at first (well_gate.py):
            # finished wells are kept rather than crashing on a re-run, and
            # empty recordings are named. Nothing else goes through it.
            py, gate = shlex.quote(str(target)), shlex.quote(str(WELL_GATE))
            body = ("#!/bin/sh\n"
                    "# Generated by Orchestration-MEA so that a hardcoded\n"
                    "# \"python3\" in the pipeline runs the configured interpreter.\n"
                    'case "$1" in *mea_analysis_routine.py)\n'
                    f'  if [ -f {gate} ] && [ "${{MEA_WELL_GATE:-1}}" != 0 ]; then\n'
                    f'    exec {py} {gate} {py} "$@"; fi ;;\n'
                    "esac\n"
                    f'exec {py} "$@"\n')

            # Replace an earlier version of this shim before reading anything:
            # it was a symlink to the interpreter binary, and exists() follows
            # the link, so read_text() decoded an ELF file and raised.
            if wrapper.is_symlink() or (wrapper.exists() and not wrapper.is_file()):
                wrapper.unlink()
            current = None
            if wrapper.is_file():
                try:
                    current = wrapper.read_text()
                except (OSError, UnicodeDecodeError):
                    current = None            # unreadable: rewrite it
            if current != body:
                wrapper.write_text(body)
                wrapper.chmod(0o755)
            return shim_dir
        except (OSError, ValueError):
            LOG.warning("Could not create the python3 shim; the driver's "
                        "subprocesses will use whatever python3 is on PATH",
                        exc_info=True)
            return None

    @staticmethod
    def exit_reason(rc: int, oomd: bool = False, network: bool = True) -> str:
        """Why a job ended with a non-zero code, in words a lab member can act on."""
        again = ("Finished wells are kept; queue the date again to finish the rest."
                 if network else "Queue the date again to retry it.")
        if rc in (-9, 137):
            why = ("stopped by the system (killed). The usual cause is the computer "
                   "running short of memory")
            if oomd:
                why += (": its memory watchdog (systemd-oomd) ends a whole analysis, "
                        "not just the well using the memory")
            return f"{why}. {again}"
        if rc < 0:
            return f"stopped by the system (signal {-rc}). {again}"
        return f"the analysis ended with an error (code {rc}); the log says where. {again}"

    @staticmethod
    def read_driver_verdict(log_path: Path) -> Optional[str]:
        """Whether a zero exit code actually meant the wells were analysed.

        ``run_pipeline_driver.py`` launches one subprocess per well and catches
        CalledProcessError itself — it logs the failure and carries on, then
        exits 0. So a run where every well died still looks successful from the
        outside. Reading the driver's own log is the only way to tell, and
        without it a whole batch reports "done" having produced nothing.
        """
        try:
            text = log_path.read_text(errors="ignore")
        except OSError:
            return None
        # Distinct wells, not matching lines. When one of the driver's log
        # handlers fails (a full disk), Python prints a traceback quoting the
        # source line (`... Launching: {command}`) and then the message as
        # `Message: '...'`, while the other handler logs it normally. Counting
        # lines made 66 wells with 27 failures read "77 of 116 failed".
        launched = len({line.split("[DRIVER] Launching:", 1)[1].strip().strip("'\"")
                        for line in text.splitlines()
                        if "[DRIVER] Launching:" in line and "{command}" not in line})
        # NWB route: a well that could not be converted was never launched.
        conv_failed = len(set(WELL_CONV_FAILED.findall(text)))
        launched += conv_failed
        # A well listed for a recording that does not contain it fails with
        # "stream_id wellNNN is not in [...]" just before the driver reports
        # it. Nothing went wrong there and nothing can be done about it, so
        # it is counted apart rather than as a failure.
        # Wells analysed in an earlier run, and wells in an empty recording,
        # are not failures either: the first keep their results, the second
        # had nothing in them.
        failed, missing, earlier, empty = set(), set(), set(), set()
        last_missing, cur, crash = None, None, None
        for line in text.splitlines():
            if "[DRIVER] Launching:" in line:
                last_missing, crash = None, None
                m = WELL_LAUNCH.search(line)
                cur = (m.group(2), m.group(1)) if m else None
            m = WELL_NOT_IN_RECORDING.search(line)
            if m:
                last_missing = m.group(1)
            if WELL_RESUME_CRASH in line:
                crash = earlier
            elif WELL_EMPTY_CRASH in line:
                crash = empty
            m = WELL_GATED.search(line)
            if m and cur and m.group(1) == cur[0]:
                (earlier if m.group(2) == "already analysed" else empty).add(cur)
            for hit in WELL_FAILED.findall(line):
                (missing if hit[0] == last_missing else crash if crash is not None
                 else failed).add(hit)
        missing -= failed
        n_failed = len(failed) + conv_failed
        if launched and n_failed and n_failed + len(missing) + len(empty) >= launched:
            return (f"the driver exited 0 but all {launched - len(missing) - len(empty)} "
                    "well subprocess(es) failed — see the driver log")
        if launched and not earlier and len(empty) + len(missing) >= launched and empty:
            return ("the driver found no signal to analyse — every recording in this "
                    "date is empty")
        said = []
        if n_failed:
            said.append(f"{n_failed} of {launched} well subprocess(es) failed "
                        "— see the driver log")
        if earlier:
            said.append(f"{len(earlier)} well(s) were already analysed in an earlier run; "
                        "their results are kept")
        if empty:
            runs = ", ".join(sorted({Path(f).parent.name for _, f in empty if f}))
            said.append(f"{len(empty)} well(s) are in an empty recording"
                        + (f" ({runs})" if runs else "") + ", so there was nothing to analyse")
        if missing:
            said.append(f"{len(missing)} well(s) are not in their recording file, "
                        "so there was nothing to analyse")
        if said:
            return "; ".join(said)
        if "No data files found" in text:
            return "the driver found no recordings to analyse"
        return None

    def _log_path_for(self, run_dir: Path, job: str) -> Path:
        """Where this run's log goes.

        Prefer the output folder so the log sits with the results it describes;
        fall back to the work dir when that is unset or not writable.
        """
        name = f"{run_dir.name}_{job}_{datetime.now():%Y%m%d_%H%M%S}.log"
        if self.cfg.logs_in_output:
            # Per project, beside that project's results.
            base = (self.cfg.activity_out_for(run_dir) if job == JOB_ACTIVITY
                    else Path(self.cfg.well_results_root(job)) / self.cfg.project_of(run_dir)
                    if job in WELL_JOBS and self.cfg.well_results_root(job)
                    else self.cfg.project_dir(run_dir))
            if base:
                try:
                    d = Path(base) / "orchestration_logs"
                    d.mkdir(parents=True, exist_ok=True)
                    probe = d / ".write_test"
                    probe.touch()
                    probe.unlink()
                    return d / name
                except OSError as exc:
                    LOG.warning("Cannot write logs to %s (%s); using %s", base, exc, self.log_dir)
        return self.log_dir / name

    def _kill_tree(self, proc: "subprocess.Popen") -> None:
        """End the driver and every well it spawned.

        The driver launches one child per well. Killing only the driver leaves
        those children holding VRAM, which is exactly the state the cooldown
        exists to avoid, so the whole process group goes — TERM first, so a
        child can close its HDF5 file, then KILL for whatever ignored it.
        """
        import signal
        try:
            pgid = os.getpgid(proc.pid)
        except (ProcessLookupError, PermissionError, AttributeError):
            pgid = None

        def send(sig):
            if pgid is not None:
                try:
                    os.killpg(pgid, sig)
                    return
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                proc.send_signal(sig)
            except (ProcessLookupError, OSError):
                pass

        send(signal.SIGTERM)
        try:
            proc.wait(timeout=max(1, self.cfg.kill_grace_seconds))
            return
        except subprocess.TimeoutExpired:
            pass
        send(signal.SIGKILL)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            LOG.error("pid %s did not die even after SIGKILL", proc.pid)

    # A staged job is stopped below this much free scratch space even when the
    # configured floor is lower: past it, every remaining well would fail.
    SCRATCH_STOP_MIN_GB = 20

    def _scratch_too_low(self, scratch: Optional[Path]) -> Optional[str]:
        """Why a staged job must stop for lack of scratch space, or None."""
        if scratch is None:
            return None
        try:
            free_gb = shutil.disk_usage(scratch).free / 2**30
        except OSError:
            return None
        floor = max(self.cfg.stage_min_free_gb, self.SCRATCH_STOP_MIN_GB)
        if free_gb >= floor:
            return None
        advice = ("run fewer dates at once" if self.cfg.driver_options.get("clean_up") else
                  "turn on \"Delete each well's working files as soon as it finishes\"")
        return (f"stopped because the scratch disk ({self._scratch_root()}) was down to "
                f"{free_gb:.0f} GB free, and at least {floor} GB must stay free. Finished "
                f"wells are kept; {advice}, then queue the date again to finish the rest.")

    def _memory_limit(self, job: str) -> Optional[float]:
        """The memory ceiling for this job in GB, or None to run without one."""
        if job != JOB_NETWORK:
            return None
        limit = memguard.resolve_limit_gb(self.cfg.memory_limit_gb, memguard.total_ram_gb(),
                                          self.cfg.max_concurrent_network)
        if limit is None:
            return None
        if not memguard.available():
            if not getattr(self, "_memguard_warned", False):
                self._memguard_warned = True
                LOG.warning("No memory ceiling: this machine cannot start a "
                            "memory-limited job (systemd-run --user --scope). "
                            "Jobs run as before, without one.")
            return None
        if memguard.oomd_kills_whole_jobs() and not getattr(self, "_oomd_warned", False):
            self._oomd_warned = True
            LOG.warning("systemd-oomd is set to kill on memory pressure for this account "
                        "(user@%d.service). A job that reaches its memory ceiling can then "
                        "be ended whole, every well of the date, instead of only the well "
                        "using the memory. An administrator can switch this off for this "
                        "account only; see docs/FIELD-NOTES.md.", os.getuid())
        return limit

    def _supervise(self, cmd: list[str], env: dict, fh, log_path: Path,
                   run_name: str, label: str, key: str,
                   scratch: Optional[Path] = None) -> tuple[int, Optional[str]]:
        """Run the driver, watching for a hang. Returns (returncode, stall reason).

        A crash is easy: the process exits and the log says why. A hang says
        nothing at all — the run sits at "Running" for hours, and because the
        GPU slot is only released when the job ends, every queued job behind it
        waits too. So progress is judged by whether the log is still growing,
        and a job that has gone quiet is killed and reported rather than left.

        A staged job (`scratch` set) is also stopped if the scratch disk runs
        down to its floor. The estimate made before it started can be wrong,
        and once the disk is full every remaining well fails in turn with "No
        space left on device"; on a shared disk, everyone else's work fails
        too. Stopping keeps the finished wells and says why.
        """
        stall_s = max(0, self.cfg.stall_minutes) * 60
        cap_s = max(0.0, self.cfg.max_runtime_hours) * 3600
        started = time.time()

        if lifecycle.SHUTDOWN.is_set():
            return -1, self.CUT_BY_SHUTDOWN
        proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                                env=env, start_new_session=True)
        lifecycle.track(proc)
        with self._active_lock:
            self._own_pids.add(proc.pid)
        LOG.info("%s [%s] pid %s started", run_name, label, proc.pid)

        last_size, last_change = -1, time.time()
        note_at = 0.0
        while True:
            try:
                # Short, so a stop asked for from the page takes effect within
                # seconds; the stall checks below are timed, not counted.
                rc = proc.wait(timeout=5)
                if lifecycle.ended_by_shutdown(rc):
                    return rc, self.CUT_BY_SHUTDOWN
                return rc, None
            except subprocess.TimeoutExpired:
                pass

            if lifecycle.SHUTDOWN.is_set():
                LOG.warning("%s [%s] the bench is shutting down — ending pid %s; the next "
                            "start carries it on", run_name, label, proc.pid)
                self._kill_tree(proc)
                return -1, self.CUT_BY_SHUTDOWN

            if self._cancel.get(key) == "held":
                LOG.warning("%s [%s] taken off the queue — ending pid %s",
                            run_name, label, proc.pid)
                self._kill_tree(proc)
                return -1, ("taken off the queue by hand while running. Finished wells "
                            "kept their checkpoints, so resuming repeats only the well "
                            "in flight.")
            if self._cancel.get(key) == "preempted":
                LOG.warning("%s [%s] making room for someone's date — ending pid %s",
                            run_name, label, proc.pid)
                self._kill_tree(proc)
                return -1, ("paused to make room for someone's date. Finished wells kept "
                            "their results, so carrying on repeats only the well in flight.")
            if self._halt.is_set() or self._cancel.get(key) == "stopped":
                LOG.warning("%s [%s] shutting down — ending pid %s",
                            run_name, label, proc.pid)
                self._kill_tree(proc)
                return -1, ("cancelled — the watcher was stopped while this job "
                            "was running. Finished wells kept their checkpoints, "
                            "so re-running repeats only the well in flight.")

            now = time.time()
            try:
                size = log_path.stat().st_size
            except OSError:
                size = last_size
            if size != last_size:
                last_size, last_change = size, now

            quiet = now - last_change
            elapsed = now - started

            # Keep the UI honest about a long, legitimately quiet run.
            if now - note_at >= 60:
                note_at = now
                self.state.update(key, detail=(
                    f"running {_hms(elapsed)} · last log output "
                    f"{_hms(quiet)} ago"))
                low = self._scratch_too_low(scratch)
                if low:
                    LOG.error("%s [%s] %s — ending pid %s", run_name, label, low, proc.pid)
                    self._kill_tree(proc)
                    return proc.returncode or -1, low

            if stall_s and quiet > stall_s:
                self._kill_tree(proc)
                return proc.returncode or -1, (
                    f"no output for {_hms(quiet)} — the job was stopped as stuck "
                    f"after running {_hms(elapsed)}. Check {log_path.name} for "
                    "where it stopped: an unresponsive GPU and a saturated "
                    "input mount both look like this from here.")
            if cap_s and elapsed > cap_s:
                self._kill_tree(proc)
                return proc.returncode or -1, (
                    f"still running after {_hms(elapsed)}, past the "
                    f"{self.cfg.max_runtime_hours:g}h limit — stopped.")

    # mea_checkpoint.ProcessingStage.SORTING_COMPLETE. Below this the pipeline
    # re-runs the sorter; at or above it, it reads sorter_output back to resume.
    SORTING_COMPLETE = 4

    def _output_roots_for(self, run_dir: Path) -> list[Path]:
        """The output folders that hold this run folder's results, and only
        those.

        The pipeline files each recording under <output>/<a>/<b>/..., where
        <a>/<b> are the two folders above its chip folder (mea_infra.py takes
        the path's parts[-6:-1]): <project>/<date> in the usual layout. Dates
        repeat across projects, and matching every <output>/*/<date> took in
        other projects' results too: a cluster job or a staged run carried
        them along and copied them back over theirs when it ended, and the
        copy failed (rsync code 24) while that project was writing its folder.
        """
        base = self.cfg.output_dir
        if not base:
            return []
        root = Path(base)
        found = [Path(self.cfg.result_dir_for(run_dir, JOB_NETWORK))]
        recs = find_recordings(run_dir, self.cfg.h5_glob, self.cfg.subfolder_for(JOB_NETWORK))
        found += [root / r.parts[-6] / r.parts[-5] for r in recs if len(r.parts) > 6]
        return [p for p in dict.fromkeys(found) if p.is_dir()]

    def clear_stale_sorter_output(self, run_dir: Path) -> list[str]:
        """Move aside sorter_output folders that would break the next run.

        SpikeInterface is called with remove_existing_folder=True, so before
        sorting a well it does shutil.rmtree(sorter_output) with no error
        handling. On this network mount that raises

            OSError: [Errno 39] Directory not empty: 'sorter_output'

        and the well exits 1. Because the pipeline resumes from its checkpoint,
        it reaches that same line within seconds on every retry — so a well
        that hits this once fails identically forever. That is what cost 8 of
        21 wells on 260818 and 5 of 27 on 260821.

        Renaming is the fix rather than a better rmtree: a rename does not need
        the directory to be empty, so it succeeds whatever is holding those
        entries — an open handle, an NFS silly-rename leftover, or a directory
        listing the client has not caught up with. Deleting the renamed folder
        is then best-effort, because by that point nothing depends on it.

        Only folders whose checkpoint says sorting did NOT complete are moved.
        At or past SORTING_COMPLETE the pipeline reads sorter_output back to
        resume, and removing it would throw away hours of finished GPU work.
        """
        roots = self._output_roots_for(run_dir)
        if not roots:
            return []
        try:
            rows = checkpoints.read_checkpoints(roots, run_dir=run_dir)
        except Exception:                                   # noqa: BLE001
            LOG.exception("Could not read checkpoints under %s", roots)
            return []

        moved: list[str] = []
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for rec in rows:
            if int(rec.get("stage") or 0) >= self.SORTING_COMPLETE:
                continue
            out = rec.get("output_dir")
            if not out:
                continue
            folder = Path(out) / "sorter_output"
            if not folder.is_dir():
                continue
            aside = folder.with_name(f"sorter_output.stale-{stamp}")
            try:
                folder.rename(aside)
            except OSError as exc:
                LOG.warning("Could not move aside %s (%s); the well may fail "
                            "when the sorter tries to clear it", folder, exc)
                continue
            moved.append(str(folder))
            try:
                shutil.rmtree(aside)
            except OSError as exc:
                LOG.info("Moved %s aside but could not delete it (%s); it is "
                         "out of the way and safe to remove later", aside, exc)
        if moved:
            LOG.info("%s: cleared %d unfinished sorter_output folder(s) left by "
                     "a previous run", run_dir.name, len(moved))
        return moved

    # Files, links and file times only (-a without permissions, group and
    # owner), and no folder times. A folder can belong to another account (the
    # results folder belongs to the lab's shared one) and a file to another
    # group, and only the owner may change those: rsync then fails with code 23
    # after copying every file. Each folder gives new files its own group.
    # --update: a file that is newer where it goes is kept. A run copies back
    # the earlier results it took with it as well as its own, and another run
    # of the same project and date (its recordings on another disk) may have
    # rewritten some of them in the meantime.
    RSYNC_ARGS = ("-rlt", "--omit-dir-times", "--partial", "--update")

    # The pipeline keeps one file per project that every date adds to:
    # <project>/<project>_y_max_summary.json, each recording's plot height
    # (for --fixed-y). A copy made elsewhere (a cluster job, local staging)
    # has only its own date in it, so copying it over the one here would lose
    # every other date. It is merged instead.
    SUMMARY = "*_y_max_summary.json"

    def _mirror(self, src: Path, dst: Path) -> None:
        """Copy a tree onto another, preferring rsync.

        rsync restarts cleanly and skips files that are already identical,
        which matters when the destination is a slow mount and the same run is
        copied back more than once.
        """
        dst.mkdir(parents=True, exist_ok=True)
        try:
            self._copy_tree(src, dst)
        finally:
            self._merge_summaries(src, dst)

    def _copy_tree(self, src: Path, dst: Path) -> None:
        rsync = shutil.which("rsync")
        if rsync:
            # binary/ is a well's uncompressed scratch copy (up to ~130 GB). It
            # is left behind only by a well that failed, it is never a result,
            # and copying it once made a copy-back outlive the server.
            # INPUT_DIR holds copies of the recordings (copy_input_first),
            # which are not results either.
            proc = subprocess.run(
                [rsync, *self.RSYNC_ARGS, "--exclude=binary/",
                 f"--exclude=/{self.INPUT_DIR}/", f"--exclude={self.SUMMARY}",
                 f"{src}{os.sep}", f"{dst}{os.sep}"],
                capture_output=True, text=True)
            if proc.returncode == 0:
                return
            LOG.warning("rsync failed (%s); falling back to a plain copy",
                        (proc.stderr.strip().splitlines() or ["?"])[-1])
        shutil.copytree(src, dst, dirs_exist_ok=True, copy_function=self._copy_unless_newer,
                        ignore=shutil.ignore_patterns("binary", self.INPUT_DIR, self.SUMMARY))

    @staticmethod
    def _copy_unless_newer(src: str, dst: str) -> str:
        """shutil.copy2, keeping a file that is newer where it goes (as rsync --update)."""
        try:
            if os.stat(dst).st_mtime > os.stat(src).st_mtime:
                return dst
        except FileNotFoundError:
            pass
        return shutil.copy2(src, dst)

    def _merge_summaries(self, src: Path, dst: Path) -> None:
        """Add the project summaries in `src` to the ones in `dst`. Entries
        are date -> chip -> recording -> value; the copied entries win. Any
        problem raises SummaryError, so the copy counts as failed and its
        source is kept; a file here that cannot be read is left as it is."""
        def merge(have: dict, new: dict) -> None:
            for k, v in new.items():
                if isinstance(v, dict) and isinstance(have.get(k), dict):
                    merge(have[k], v)
                else:
                    have[k] = v

        for f in src.rglob(self.SUMMARY):
            rel = f.relative_to(src)
            if {"binary", self.INPUT_DIR} & set(rel.parts):
                continue
            target = dst / rel
            try:
                new = json.loads(f.read_text())
                with self._summary_lock:
                    try:
                        have = json.loads(target.read_text())
                    except FileNotFoundError:
                        have = {}
                    if not isinstance(new, dict) or not isinstance(have, dict):
                        raise ValueError("not a summary file")
                    merge(have, new)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
                    tmp.write_text(json.dumps(have, indent=2))
                    os.replace(tmp, target)
            except (OSError, ValueError) as exc:
                raise SummaryError(f"{target}: {exc}") from exc

    def _mirror_unless_stopped(self, src: Path, dst: Path, key: str) -> bool:
        """_mirror, given up when the run is taken off the queue or the
        server stops. False when it was given up. A copy over the network can
        take minutes, and a hold must not wait for it."""
        rsync = shutil.which("rsync")
        if not rsync:
            self._mirror(src, dst)
            return True
        dst.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile("w+") as err, subprocess.Popen(
                [rsync, *self.RSYNC_ARGS, "--exclude=binary/", f"--exclude=/{self.INPUT_DIR}/",
                 f"{src}{os.sep}", f"{dst}{os.sep}"],
                stdout=subprocess.DEVNULL, stderr=err) as proc:
            while proc.poll() is None:
                if key in self._cancel or self._halt.is_set() or lifecycle.SHUTDOWN.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    return False
                time.sleep(0.5)
            if proc.returncode != 0:
                err.seek(0)
                lines = err.read().strip().splitlines()
                raise OSError(f"rsync failed: {lines[-1] if lines else proc.returncode}")
        return True

    def _scratch_root(self) -> Path:
        return Path(self.cfg.scratch_dir or (Path(self.cfg.work_dir) / "scratch"))

    # One well's float32 binary against the size of the whole .h5 it came from.
    #
    # Measured, not derived: 260903/M07037/Network/000095 is 26 GB on disk and
    # produced an 81 GB binary for a single well — a ratio of 3.1 against the
    # *entire* file, not against one well's share of it. The MaxWell .h5 is
    # compressed, so its size on disk says very little about the uncompressed
    # working set, and dividing by the well count (the obvious thing, which I
    # did first) underestimates by roughly six times.
    #
    # Rounded up from 3.1, because this decides whether it is safe to write to
    # a shared volume at 99% full, and the cost of guessing low there falls on
    # other people.
    BINARY_VS_RAW = 3.5
    # Every well's binary together against the size of all the run's .h5
    # files, for when no well's binary is deleted before the run ends.
    # Measured on 2026-10-21: 11.4 (260907), 11.5 (260901) and 12.7 (261003).
    # The binary is float32, twice the 16-bit samples on disk, and the .h5
    # is gzip-compressed about six-fold. Rounded up, as above.
    ALL_WELLS_VS_RAW = 14.0

    def _staging_estimate_gb(self, run_dir: Path) -> float:
        """Roughly how much scratch this run needs at its peak.

        With "Delete each well's working files as soon as it finishes"
        (--clean-up) on, only one well's working set exists at a time, because
        the binary and sorter_output go as each well finishes. The peak is then set by the
        largest single recording. With it off, every well's binary stays
        until the run ends, so the peak is all of them together. The estimate
        once assumed clean-up regardless: on 2026-10-20 it judged a 3.6 TB
        scratch disk big enough for 261003, which needed about 6.5 TB, and
        the disk filled.
        """
        try:
            recs = find_recordings(run_dir, self.cfg.h5_glob,
                                   self.cfg.subfolder_for(JOB_NETWORK))
            sizes = [p.stat().st_size for p in recs]
        except OSError:
            return float("inf")            # unknown size: decline to stage
        # Copied first, every recording sits on the scratch disk for the
        # whole run, next to the working files.
        copies = sum(sizes) if self.cfg.copy_input_first else 0
        if self.cfg.driver_options.get("clean_up"):
            return (max(sizes, default=0) * self.BINARY_VS_RAW + copies) / 2**30
        return (sum(sizes) * self.ALL_WELLS_VS_RAW + copies) / 2**30

    # Inside a run's scratch folder: the copies of its recordings. Excluded
    # from the copy back, and deleted with the folder.
    INPUT_DIR = ".input"

    def _copy_input(self, run_dir: Path, local: Path, key: str) -> Optional[Path]:
        """Copy the run's recordings into <local>/INPUT_DIR and return the
        folder to give the driver, or None to read the originals as before.

        Only reads the originals. The copy keeps <project>/<date>/<chip>/
        Network/<run>/ because MEA-Analysis takes project, date and chip from
        those path components; any other layout is left uncopied. Stops early,
        returning None, if the run is cancelled meanwhile.
        """
        dest = local / self.INPUT_DIR / self.cfg.project_of(run_dir) / run_dir.name
        source = run_dir.resolve()
        target = dest.resolve()
        # The copies are deleted later. They must never be, or sit inside,
        # anything that is input.
        inputs = [source] + [r.resolve() for r in self.cfg.input_roots()]
        if any(target == p or p in target.parents or target in p.parents for p in inputs):
            LOG.error("%s: not copying recordings to %s: it overlaps the input folder",
                      run_dir.name, target)
            return None
        recs = find_recordings(run_dir, self.cfg.h5_glob, self.cfg.subfolder_for(JOB_NETWORK))
        rels = [r.relative_to(run_dir) for r in recs]
        if not recs or any(len(r.parts) != 4 for r in rels):
            LOG.info("%s: recordings are not laid out as <chip>/Network/<run>/; "
                     "reading them where they are", run_dir.name)
            return None
        total = sum(r.stat().st_size for r in recs)
        done = 0
        started = time.time()
        for i, (rec, rel) in enumerate(zip(recs, rels), 1):
            if key in self._cancel:
                return None
            self.state.update(key, detail=f"copying recordings to the fast disk "
                                          f"({i} of {len(recs)}, {done / 2**30:.0f} of "
                                          f"{total / 2**30:.0f} GB)")
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(rec, out)
            meta = rec.parent / ".metadata"
            if meta.is_file():
                shutil.copyfile(meta, out.parent / ".metadata")
            done += rec.stat().st_size
        LOG.info("%s: copied %d recording(s), %.1f GB, to %s in %s", run_dir.name,
                 len(recs), total / 2**30, dest, _hms(time.time() - started))
        return dest

    def _stage_in(self, run_dir: Path) -> Optional[tuple[Path, list[str]]]:
        """Prepare a local output directory, returning it and the patched flag.

        Existing results for this run are copied down first, so the pipeline's
        checkpoints still resume — otherwise staging would silently re-run
        wells that had already finished.
        """
        # <scratch>/<project>/<date>: dates repeat across projects, and a
        # shared <scratch>/<date> would let one job delete another's live
        # scratch below.
        local = self._scratch_root() / self.cfg.project_of(run_dir) / run_dir.name
        left = self._left_mark(local)
        if left.exists():
            # The copy back a shutdown skipped: done now, before the scratch is
            # replaced, or the wells finished then would be analysed again.
            try:
                if local.is_dir():
                    LOG.info("%s: copying back the results a shutdown left at %s",
                             run_dir.name, local)
                    self._mirror(local, Path(self.cfg.output_dir))
                left.unlink(missing_ok=True)
            except (OSError, shutil.Error, SummaryError) as exc:
                # Kept, mark and all; this run goes straight to the output folder.
                LOG.error("%s: could not copy back the results a shutdown left at %s (%s); "
                          "they are kept there", run_dir.name, local, exc)
                return None
        try:
            if local.exists() and self._may_delete(local.resolve()):
                shutil.rmtree(local, ignore_errors=True)
            local.mkdir(parents=True, exist_ok=True)
            need_gb = self._staging_estimate_gb(run_dir)
            floor = max(0, self.cfg.stage_min_free_gb)
            with self._stage_lock:
                free_gb = shutil.disk_usage(local).free / 2**30
                reserved = sum(self._stage_reserved.values())
                fits = free_gb - reserved - need_gb >= floor
                if fits:
                    self._stage_reserved[str(local)] = need_gb
            # Outside the lock: _remove_scratch takes it too.
            if not fits:
                LOG.warning(
                    "%s: not staging — %.0f GB free at %s, %.0f GB already promised "
                    "to other staged runs, this run needs about %.0f GB, and %d GB "
                    "must stay free. Running against the output directory instead "
                    "(slower, but it cannot fill the scratch disk).%s", run_dir.name, free_gb,
                    self._scratch_root(), reserved, need_gb, floor,
                    "" if self.cfg.driver_options.get("clean_up") else
                    " With \"Delete each well's working files as soon as it finishes\" "
                    "on, only one well's working files would be on the disk at a time.")
                self._remove_scratch(local)
                return None
            LOG.info("%s: staging locally — %.0f GB free, %.0f GB promised elsewhere, "
                     "about %.0f GB needed", run_dir.name, free_gb, reserved, need_gb)
            for existing in self._output_roots_for(run_dir):
                # <output>/<project>/<date>  ->  <local>/<project>/<date>
                rel = existing.relative_to(Path(self.cfg.output_dir))
                LOG.info("%s: copying previous results down to %s",
                         run_dir.name, local / rel)
                self._mirror(existing, local / rel)
            # From here until the copy back, the newest results are only on
            # scratch. Marked before the job starts, so that a crash or a power
            # loss leaves the mark as well: the next run copies them back first.
            self._left_mark(local).touch()
        except OSError as exc:
            LOG.warning("%s: could not prepare local staging (%s); running "
                        "against the output directory directly", run_dir.name, exc)
            self._remove_scratch(local)
            return None
        return local, []

    @staticmethod
    def _left_mark(local: Path) -> Path:
        """Beside a run's scratch while its results are not copied back yet
        (_stage_in to _stage_out). Beside, not inside, or the copy would carry it."""
        return local.with_name(local.name + ".copy-back-pending")

    def _leave_on_scratch(self, run_dir: Path, local: Path) -> None:
        """At a shutdown: keep the staged results where they are, marked since
        _stage_in, for the next run of the date to copy back. Copying them now
        can take half an hour, and the service manager stops waiting after a minute."""
        LOG.warning("%s: results left at %s; the next run of this date copies them back",
                    run_dir.name, local)
        with self._stage_lock:
            self._stage_reserved.pop(str(local), None)

    def _may_delete(self, target: Path) -> bool:
        """Whether a scratch path may be deleted: inside the scratch root, and
        clear of the input folder and of every network mount (the NAS holds
        the original recordings; nothing here ever deletes there)."""
        root = self._scratch_root().resolve()
        if root not in target.parents:
            LOG.error("Refusing to delete %s: not inside the scratch root %s", target, root)
            return False
        guarded = [Path(m) for m in network_mounts()]
        guarded += [r.resolve() for r in self.cfg.input_roots()]
        for g in guarded:
            if target == g or g in target.parents or target in g.parents:
                LOG.error("Refusing to delete %s: it overlaps %s, which holds input data",
                          target, g)
                return False
        return True

    def _remove_scratch(self, local: Path) -> None:
        """Delete one run's scratch, release its reservation, and remove the
        project folder and scratch root once nothing else is staged there.

        Only ever touches paths inside the configured scratch root: the run's
        own folder unconditionally, its parents only if empty (rmdir).
        """
        with self._stage_lock:
            self._stage_reserved.pop(str(local), None)
        root = self._scratch_root().resolve()
        try:
            target = local.resolve()
        except OSError:
            return
        if not self._may_delete(target):
            return
        # Nothing left to copy back: the results were copied, or there were none.
        self._left_mark(local).unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)
        for d in (target.parent, root):
            if d == root.parent:
                break
            try:
                d.rmdir()                      # only succeeds when empty
            except OSError:
                break

    def _stage_out(self, run_dir: Path, local: Path) -> bool:
        """Copy staged results to the real output directory and clean up.

        Runs whether or not the job succeeded: a killed or failed run still
        leaves checkpoints and finished wells worth keeping, and discarding
        them would mean redoing that work.
        """
        dest = Path(self.cfg.output_dir)
        try:
            LOG.info("%s: copying results to %s", run_dir.name, dest)
            started = time.time()
            self._mirror(local, dest)
            LOG.info("%s: results copied in %s", run_dir.name,
                     _hms(time.time() - started))
        except (OSError, shutil.Error, SummaryError) as exc:
            LOG.error("%s: could not copy staged results to %s (%s). They are "
                      "kept at %s — copy them across before re-running, or "
                      "that work is repeated.", run_dir.name, dest, exc, local)
            with self._stage_lock:
                self._stage_reserved.pop(str(local), None)
            return False
        self._remove_scratch(local)
        LOG.info("%s: scratch at %s deleted", run_dir.name, local)
        return True

    def _join_line(self, job: str, key: str) -> None:
        with self._line_cv:
            self._place_in_line(self._line.setdefault(job, []), key)

    def _place_in_line(self, line: list[str], key: str) -> None:
        """Put `key` in line: a priority run behind the priority runs already
        waiting, a regular run behind the regular ones, an old project at the
        very back. Called holding _line_cv."""
        if key in line:
            return
        if key in self._priority:
            at = next((i for i, k in enumerate(line) if k not in self._priority), len(line))
        elif key in self._backfill:
            at = len(line)
        else:
            at = next((i for i, k in enumerate(line) if k in self._backfill), len(line))
        line.insert(at, key)

    def set_priority(self, keys: list[str], on: bool) -> list[str]:
        """Make waiting runs priority (or regular again) and move them in
        line. Returns the keys that changed. Runs already started, or already
        handed to the cluster, are left as they are."""
        changed: list[str] = []
        with self._line_cv:
            for key in keys:
                job = key.rsplit("::", 1)[-1]
                line = self._line.get(job, [])
                if key not in line or (key in self._priority) == on:
                    continue
                line.remove(key)
                if on:
                    self._priority.add(key)
                    # Moved up by a person: no longer an old project waiting
                    # its turn, and not to be stopped for anyone.
                    self._backfill.discard(key)
                else:
                    self._priority.discard(key)
                self._place_in_line(line, key)
                changed.append(key)
            self._line_cv.notify_all()
        for key in changed:
            self.state.update(key, priority=on, **({"backfill": False} if on else {}))
        return changed

    # -- old projects (backfill.py) ------------------------------------------ #
    def line_now(self, job: str) -> list[str]:
        """The runs waiting for a slot, first to start first."""
        with self._line_cv:
            return list(self._line.get(job, []))

    def is_backfill(self, key: str) -> bool:
        return key in self._backfill

    def slot_count(self, job: str) -> int:
        """How many of this kind run at once: on the cluster, how many dates
        are handed to it."""
        slot = self._slots.get(job)
        if slot is not None and hasattr(slot, "size"):
            return slot.size
        return max(1, self.cfg.max_concurrent_network if job == JOB_NETWORK
                   else self.cfg.max_concurrent_activity)

    def slots_in_use(self, job: str) -> int:
        """Slots taken, counting a job in its GPU cool-down: it holds its slot
        before it counts as running."""
        slot = self._slots.get(job)
        if slot is not None and hasattr(slot, "size"):
            return max(0, slot.size - slot._value)   # threading.Semaphore keeps its count here
        with self._active_lock:
            return self._active.get(job, 0)

    def preempt(self, key: str) -> bool:
        """Stop an old project's run so a person's run can have its slot.

        It ends as "preempted", not failed, and backfill.py starts it again
        later. As with a hold, only the well in flight is lost: finished wells
        keep their results, and well_gate.py skips them when it carries on.
        False when there is nothing to stop (not an old project, not waiting
        or running, or already being stopped).
        """
        if key not in self._backfill or key in self._cancel:
            return False
        if self.state.status(key) not in ("dispatched", "queued", "running"):
            return False
        self._cancel[key] = "preempted"
        folder, job = key.rsplit("::", 1)
        LOG.warning("%s [%s] paused to make room for someone's date", Path(folder).name,
                    JOB_LABELS.get(job, job))
        return True

    def being_preempted(self) -> list[str]:
        return [k for k, why in list(self._cancel.items()) if why == "preempted"]

    def _leave_line(self, job: str, key: str) -> None:
        with self._line_cv:
            line = self._line.setdefault(job, [])
            if key in line:
                line.remove(key)
                self._line_cv.notify_all()

    def _take_slot(self, job: str, key: str, slot: threading.Semaphore,
                   timeout: float = 0) -> bool:
        """Take a slot when it is this job's turn: it is first in line and a
        slot is free. Waits up to `timeout` seconds."""
        deadline = time.time() + timeout
        with self._line_cv:
            line = self._line.setdefault(job, [])
            self._place_in_line(line, key)
            while True:
                if line and line[0] == key and slot.acquire(blocking=False):
                    line.pop(0)
                    self._line_cv.notify_all()
                    return True
                left = deadline - time.time()
                if left <= 0:
                    return False
                # A freed slot does not notify; the wait is short instead.
                self._line_cv.wait(min(left, 1.0))

    def queue_position(self, job: str, key: str) -> Optional[int]:
        """1 for the next job to start, None if it is not waiting."""
        with self._line_cv:
            line = self._line.get(job, [])
            return line.index(key) + 1 if key in line else None

    def _run_job(self, run_dir: Path, job: str, key: str,
                 cmd: list[str], log_path: Path) -> None:
        try:
            self._run_job_inner(run_dir, job, key, cmd, log_path)
        finally:
            # However the job ended, it must not hold up the line.
            self._leave_line(job, key)

    def _run_job_inner(self, run_dir: Path, job: str, key: str,
                       cmd: list[str], log_path: Path) -> None:
        label = JOB_LABELS.get(job, job)
        slot = self._slots.get(job)
        limit = self.slot_count(job)

        # Check the GPU before taking the slot, not after. A job that fails
        # here has not blocked anything; one that hangs after taking the slot
        # blocks every job behind it.
        # Spike detection without sorting never touches the GPU, so a broken
        # driver must not block it.
        sorting = not self.cfg.driver_options.get("skip_spikesorting")
        cluster = self.cfg.on_cluster(job)
        if job == JOB_NETWORK and sorting and not self.cfg.dry_run and not cluster:
            gpu = self.check_gpu(self._analysis_python(cmd, job))
            if not gpu.get("ok"):
                msg = ("the GPU is not usable, so spike sorting was not started — "
                       + str(gpu.get("error", "unknown reason")))
                self.state.update(key, status="failed", completed_at=_now(), error=msg)
                LOG.error("%s [%s] %s", run_dir.name, label, msg)
                self.on_event("failed", {"run": run_dir.name, "job": job, "error": msg})
                self._ended_early(key)
                return

        # Wait for a slot before starting. Kilosort4 reserves many GB of VRAM,
        # so two concurrent Network jobs OOM on a single GPU. The run stays
        # "Queued" while waiting and holds nothing.
        if slot is not None and not self._take_slot(job, key, slot):
            with self._active_lock:
                busy = self._active.get(job, 0)
            pos = self.queue_position(job, key) or 1
            LOG.info("%s [%s] queued — %d/%d %s slot(s) busy, %d in line ahead",
                     run_dir.name, label, busy, limit, label.lower(), pos - 1)
            self.state.update(key, detail=f"queued — waiting for a free {label.lower()} slot")
            self.on_event("queued", {"run": run_dir.name, "job": job})
            wait = max(1, self.cfg.queue_poll_seconds)
            while (not self._halt.is_set() and key not in self._cancel
                   and not lifecycle.SHUTDOWN.is_set()):
                if self._take_slot(job, key, slot, timeout=wait):
                    break
            else:
                if self._end_cancelled_before_start(key):
                    return
                if lifecycle.SHUTDOWN.is_set():
                    # Still in line: the next start marks it interrupted and carries it on.
                    LOG.warning("%s [%s] not started: the bench is shutting down", run_dir.name, label)
                    return
                self.state.update(key, status="failed", completed_at=_now(),
                                  error="server shut down before the job could start")
                return

            # Let the previous job's GPU memory actually be reclaimed.
            cool = (self.cfg.gpu_cooldown_seconds
                    if job == JOB_NETWORK and not self.cfg.on_cluster(job) else 0)
            if cool > 0:
                LOG.info("%s [%s] waiting %ss for GPU memory to free", run_dir.name, label, cool)
                self.state.update(key, detail=f"starting in {cool}s (GPU cooldown)")
                self._halt.wait(cool)

        # Taken off the queue while waiting for its slot or its cooldown.
        if key in self._cancel:
            if slot is not None:
                slot.release()
            self._end_cancelled_before_start(key)
            return

        # After the slot is held, so nothing else is writing into this run's
        # output while folders are moved, and before the driver starts, since
        # it hits the sorter within seconds when resuming from a checkpoint.
        if job == JOB_NETWORK and not self.cfg.dry_run:
            try:
                self.clear_stale_sorter_output(run_dir)
            except Exception:                               # noqa: BLE001
                LOG.exception("%s: clearing stale sorter output failed; "
                              "continuing to the run anyway", run_dir.name)

        if cluster:
            self._run_on_cluster(run_dir, job, key, cmd, log_path, slot)
            return

        staged: Optional[Path] = None
        if job == JOB_NETWORK and self.cfg.stage_locally and not self.cfg.dry_run:
            prepared = self._stage_in(run_dir)
            if prepared:
                staged, _ = prepared
                cmd = [str(staged) if c == str(self.cfg.output_dir) else c
                       for c in cmd]
                if str(staged) not in cmd:
                    # The flag is built from driver_options, so the path should
                    # appear verbatim. If it does not, staging would run the job
                    # against the NAS while pretending otherwise — say so and
                    # fall back rather than quietly doing the slow thing.
                    LOG.warning("%s: could not point the driver at %s; running "
                                "against the output directory instead",
                                run_dir.name, staged)
                    self._remove_scratch(staged)
                    staged = None
                else:
                    self.state.update(key, detail=f"staged on local disk: {staged}")
                    LOG.info("%s [%s] staging output at %s", run_dir.name, label, staged)

        # Counted in the run's time: it is part of what the analysis costs.
        prep_started: Optional[float] = None
        if staged is not None and self.cfg.copy_input_first and not self.cfg.nwb_convert:
            prep_started = time.time()
            try:
                copied = self._copy_input(run_dir, staged, key)
            except OSError as exc:
                LOG.warning("%s: could not copy the recordings to the fast disk (%s); "
                            "reading them where they are", run_dir.name, exc)
                copied = None
                partial = (staged / self.INPUT_DIR).resolve()
                if self._may_delete(partial):
                    shutil.rmtree(partial, ignore_errors=True)
            if copied is not None:
                src = str(run_dir)
                cmd = [str(copied) if c == src else
                       str(copied / Path(c).relative_to(run_dir))
                       if c.startswith(src + os.sep) else c
                       for c in cmd]
                self.state.update(key, detail=f"analysing the copies on the fast disk: {copied}")

        # Taken off the queue while its folder was being prepared (clearing
        # old sorter output and staging take seconds to minutes): end it now,
        # not after the analysis has started.
        if key in self._cancel:
            if staged is not None:
                self._remove_scratch(staged)
            if slot is not None:
                slot.release()
            self._end_cancelled_before_start(key)
            return

        started = prep_started or time.time()
        with self._active_lock:
            self._active[job] = self._active.get(job, 0) + 1
        self.state.update(key, status="running", started_at=_now())
        self.on_event("running", {"run": run_dir.name, "job": job})
        cut = False
        try:
            env = dict(os.environ)
            # Reduces CUDA fragmentation, which is what the allocator suggests
            # after an OOM. Harmless for the CPU-only activity scan.
            env.setdefault("PYTORCH_ALLOC_CONF", "expandable_segments:True")

            # run_pipeline_driver.py launches each well with a bare "python3"
            # resolved from PATH, so choosing the interpreter for the driver is
            # not enough — its children would still get whichever python3 the
            # service happens to see and die on the first import.
            #
            # Prepending the interpreter's own bin directory is not reliable:
            # a virtualenv may expose only "python" or "python3.11", and then
            # "python3" still falls through to /usr/bin. So point a shim
            # directory's "python3" at the exact interpreter and put that first.
            interp = self._analysis_python(cmd, job)
            shim = self._python3_shim(interp)
            if shim:
                env["PATH"] = str(shim) + os.pathsep + env.get("PATH", "")
                venv = Path(interp).expanduser().parent.parent
                if (venv / "pyvenv.cfg").is_file():
                    env["VIRTUAL_ENV"] = str(venv)
                    env.pop("PYTHONHOME", None)

            with open(log_path, "w") as fh:
                # Header first: every failure so far has come down to which
                # interpreter ran what, and that was invisible in every log.
                for line in self._env_banner(cmd, env, interp, job):
                    fh.write(line + "\n")
                mem_limit = self._memory_limit(job)
                run_cmd = cmd
                if mem_limit is not None:
                    run_cmd = memguard.wrap(cmd, mem_limit, memguard.own_service_unit())
                    fh.write(f"memory ceiling: {mem_limit:g} GB for this job\n")
                    LOG.info("%s [%s] memory ceiling %g GB", run_dir.name, label, mem_limit)
                fh.write("-" * 72 + "\n")
                fh.flush()
                rc, stall = self._supervise(run_cmd, env, fh, log_path,
                                            run_dir.name, label, key, scratch=staged)
            if stall == self.CUT_BY_SHUTDOWN:
                # Left "running": the next start marks it interrupted and carries it on.
                cut = True
                LOG.warning("%s [%s] left for the next start to carry on", run_dir.name, label)
                if staged is not None:
                    self._leave_on_scratch(run_dir, staged)
                    staged = None
                return
            # The driver carries on after a killed well, so the job can still
            # end "done". Say so, or the missing well is a mystery later.
            mem_note = None
            killed = memguard.count_killed(log_path) if mem_limit is not None else 0
            if killed:
                mem_note = (f"{killed} well(s) were stopped, most likely for reaching the "
                            f"{mem_limit:g} GB memory ceiling; the other wells were not affected")
                LOG.warning("%s [%s]: %s", run_dir.name, label, mem_note)
            # Copy staged results back *before* the run is marked finished.
            # A finished run is what triggers its report, and marking it done
            # first let a report be built from a half-copied folder.
            copy_error = None
            if staged is not None:
                self.state.update(key, detail="copying results from local scratch")
                if not self._stage_out(run_dir, staged):
                    copy_error = (f"results could not be copied from local scratch; they are "
                                  f"kept at {staged}")
                staged = None
            if copy_error:
                self.state.update(key, status="failed", completed_at=_now(), returncode=rc,
                                  error=copy_error, duration_s=round(time.time() - started, 1))
                LOG.error("%s [%s] %s", run_dir.name, label, copy_error)
                self.on_event("failed", {"run": run_dir.name, "job": job, "error": copy_error})
                return
            self._conclude(run_dir, job, key, label, rc, stall, log_path, started,
                           mem_limit, mem_note,
                           oomd=mem_limit is not None and memguard.oomd_kills_whole_jobs())
        except Exception as exc:  # noqa: BLE001
            self.state.update(key, status="failed", completed_at=_now(), error=str(exc))
            LOG.exception("%s [%s]: dispatch raised", run_dir.name, label)
            self.on_event("failed", {"run": run_dir.name, "job": job, "error": str(exc)})
        finally:
            # Before the slot is released: the copy is this run's own work, and
            # letting the next Kilosort job start on top of it would put both
            # on the mount at once.
            if staged is not None:
                try:
                    self._stage_out(run_dir, staged)
                except Exception:                           # noqa: BLE001
                    LOG.exception("%s: copying staged results back failed; they "
                                  "are still at %s", run_dir.name, staged)
            # Always release, so one crashed job cannot deadlock the queue.
            with self._active_lock:
                self._active[job] = max(0, self._active.get(job, 1) - 1)
            if slot is not None:
                slot.release()
            # Terminal either way — a failed job must still close its batch, or
            # the batch would never finish and no report would ever be built.
            # A job cut by the shutdown is not terminal: its batch and date
            # stay open for the next start.
            self._cancel.pop(key, None)
            if not cut:
                self._batch_finished(key)
                self._date_finished(key)

    def _conclude(self, run_dir: Path, job: str, key: str, label: str, rc: int,
                  stall: Optional[str], log_path: Path, started: float,
                  mem_limit: Optional[float] = None, mem_note: Optional[str] = None,
                  oomd: bool = False) -> None:
        """Record how a job that ran ended: held, stopped, failed or done."""
        if stall and self._cancel.get(key) == "held":
            self.state.update(key, status="held", completed_at=_now(), returncode=rc,
                              error=None, detail=self.HELD_DETAIL,
                              duration_s=round(time.time() - started, 1))
            LOG.warning("%s [%s] stopped and put on hold", run_dir.name, label)
            self.on_event("held", {"run": run_dir.name, "job": job})
            return
        if stall and self._cancel.get(key) == "preempted":
            self.state.update(key, status="preempted", completed_at=_now(), returncode=rc,
                              error=None, detail=self.PREEMPTED_DETAIL,
                              duration_s=round(time.time() - started, 1))
            LOG.warning("%s [%s] paused for someone's date; it carries on later",
                        run_dir.name, label)
            self.on_event("preempted", {"run": run_dir.name, "job": job})
            return
        if stall:
            self.state.update(key, status="failed", completed_at=_now(),
                              returncode=rc, error=stall,
                              duration_s=round(time.time() - started, 1))
            LOG.error("%s [%s] %s (log: %s)", run_dir.name, label, stall, log_path)
            self.on_event("failed", {"run": run_dir.name, "job": job,
                                     "error": stall})
            return
        ok = rc == 0
        # A zero exit code is necessary but not sufficient: the driver
        # reports success even when every well failed.
        verdict = self.read_driver_verdict(log_path) if ok and job not in WELL_JOBS else None
        all_failed = bool(verdict and verdict.startswith("the driver exited 0 but all"))
        if verdict:
            LOG.warning("%s [%s]: %s", run_dir.name, label, verdict)
        if all_failed or (verdict and verdict.startswith("the driver found no")):
            ok = False
        error = None
        if not ok:
            # A failed job must say why. Killed by the system, the driver
            # has no chance to log anything, and the run showed only
            # "failed" with no reason at all.
            error = verdict if rc == 0 else self.exit_reason(
                rc, oomd=oomd, network=job == JOB_NETWORK) + (
                " The Nextflow reports are in the date's nextflow/ folder." if job == JOB_NEXTFLOW
                else " Each well's logs are in its folder of the date's results."
                if job in (JOB_CUSTOM, JOB_AXON, *SORTERS)
                else "")
        self.state.update(
            key,
            status="done" if ok else "failed",
            completed_at=_now(),
            returncode=rc,
            error=error,
            detail=("; ".join(x for x in (verdict, mem_note) if x) or None) if ok else None,
            duration_s=round(time.time() - started, 1),
        )
        (LOG.info if ok else LOG.error)(
            "%s [%s] finished with code %s (log: %s)%s",
            run_dir.name, label, rc, log_path, f": {error}" if error else "")
        self.on_event("done" if ok else "failed",
                      {"run": run_dir.name, "job": job, "returncode": rc,
                       **({"error": error} if error else {})})

    # -- the Slurm cluster: one date, one job -------------------------------- #
    # Consecutive failed status queries before a job is given up as unknown.
    CLUSTER_LOST_AFTER = 30

    def _slurm(self) -> "slurm_backend.SlurmClient":
        return slurm_backend.SlurmClient(self.cfg.slurm_client)

    def _cluster_out(self, token: str) -> Path:
        return Path(self.cfg.slurm_results_dir) / token

    def _run_on_cluster(self, run_dir: Path, job: str, key: str, cmd: list[str],
                        log_path: Path, slot: Optional[threading.Semaphore]) -> None:
        """Hand one date to the Slurm queue and see it through. Holds this
        server's slot until the job has ended and its results are here."""
        label = JOB_LABELS.get(job, job)
        detached = cut = False
        with self._active_lock:
            self._active[job] = self._active.get(job, 0) + 1
        try:
            if lifecycle.SHUTDOWN.is_set():
                # Not sent: left in flight for the next start to carry on.
                cut = True
                return
            if job in WELL_JOBS:
                detached = self._run_nextflow(run_dir, key, label, log_path)
                return
            sub = self._submit_to_cluster(run_dir, key, cmd, log_path)
            if sub is None:
                return
            detached = self._see_cluster_job_through(run_dir, job, key, label, log_path, cmd, sub)
        except lifecycle.ShutdownCut:
            cut = True
            LOG.warning("%s [%s] not sent: the bench is shutting down", run_dir.name, label)
        except Exception as exc:  # noqa: BLE001
            self.state.update(key, status="failed", completed_at=_now(), error=str(exc))
            LOG.exception("%s [%s]: the cluster job raised", run_dir.name, label)
            self.on_event("failed", {"run": run_dir.name, "job": job, "error": str(exc)})
        finally:
            with self._active_lock:
                self._active[job] = max(0, self._active.get(job, 1) - 1)
            if slot is not None:
                slot.release()
            if not detached and not cut:
                self._cancel.pop(key, None)
                self._batch_finished(key)
                self._date_finished(key)

    def _submit_to_cluster(self, run_dir: Path, key: str, cmd: list[str],
                           log_path: Path) -> Optional[dict]:
        """Write the job's shared folder and submit it. The Slurm job id is
        saved before anything else happens, so a restart finds the job
        instead of submitting it twice. None when it was not submitted (the
        run is then already marked failed)."""
        def fail(msg: str) -> None:
            self._fail_before_start(run_dir, JOB_NETWORK, key, msg)

        nas = self.cfg.slurm_nas_here.rstrip("/")
        if not path_is_within(run_dir, nas):
            fail(f"this date is not on the NAS ({nas}), so the cluster's computers cannot "
                 "read it. Analyse it with “Where analyses run” set to this computer.")
            return None
        recs = find_recordings(run_dir, self.cfg.h5_glob, self.cfg.subfolder_for(JOB_NETWORK))
        if not recs:
            fail("no recordings found to send to the cluster")
            return None
        rels = [str(r.relative_to(run_dir)) for r in recs]
        project = self.cfg.project_of(run_dir)
        token = slurm_backend.token_for(project, run_dir.name, uuid.uuid4().hex[:10])
        out = self._cluster_out(token)
        # What a part sent again after the cluster's time limit is measured against.
        self.state.update(key, cluster_wells_at_submit=self._finished_wells(run_dir))
        part = int(self.state.get(key).get("cluster_part") or 1)

        # The pipeline's own arguments, with this machine's paths swapped out.
        src = str(run_dir)
        target_rel = ""
        if len(cmd) > 2 and cmd[2] != src and cmd[2].startswith(src + os.sep):
            target_rel = cmd[2][len(src) + 1:]
        args = [slurm_backend.OUT if c == str(self.cfg.output_dir) else c for c in cmd[3:]]

        # Earlier results of this date go with it, so finished wells are
        # skipped. Copied here, before submitting: the job cannot see this
        # machine's results folder.
        try:
            out.mkdir(parents=True)
            # The well check goes with the job (see slurm_backend.job_script).
            gate = out / ".gate"
            gate.mkdir()
            for f in (WELL_GATE, WELL_GATE.parent / "checkpoints.py"):
                shutil.copy2(f, gate / f.name)
            for existing in self._output_roots_for(run_dir):
                rel = existing.relative_to(Path(self.cfg.output_dir))
                self.state.update(key, detail="copying earlier results for the cluster")
                if not self._mirror_unless_stopped(existing, out / "seed" / rel, key):
                    self._remove_cluster_out(out)
                    if self._end_cancelled_before_start(key):
                        return None
                    if lifecycle.SHUTDOWN.is_set():
                        raise lifecycle.ShutdownCut(run_dir.name)
                    fail("server shut down before the job could start")
                    return None
        except (OSError, shutil.Error) as exc:
            self._remove_cluster_out(out)
            fail(f"could not prepare the job's shared folder {out}: {exc}")
            return None

        sorting = not self.cfg.driver_options.get("skip_spikesorting")
        script = slurm_backend.job_script(
            token=token, project=project, date=run_dir.name, nodes=self.cfg.slurm_nodes,
            nas_rel=str(run_dir.relative_to(nas)), recordings=rels, args=args,
            scratch_root=self.cfg.slurm_scratch_dir, results_root=self.cfg.slurm_results_dir,
            hdf5_plugin_path=self.cfg.slurm_hdf5_plugin_path, target_rel=target_rel)
        names = [n["node"] for n in self.cfg.slurm_nodes]
        node = ((self.cfg.slurm_gpu_node or None) if sorting else None) or \
               (names[0] if len(names) == 1 else None)
        note = (f"part {part}: carrying on after the cluster's time limit stopped the part "
                "before; its finished wells are kept\n") if part > 1 else ""
        return self._hand_to_slurm(run_dir, JOB_NETWORK, key, out, token, script, log_path,
                                   cpus=self.cfg.slurm_cpus, mem_gb=self.cfg.slurm_mem_gb,
                                   hours=self.cfg.slurm_hours, gpu=sorting, node=node,
                                   name=f"mea-{run_dir.name}", note=note)

    def _hand_to_slurm(self, run_dir: Path, job: str, key: str, out: Path, token: str,
                       script: str, log_path: Path, *, cpus: int, mem_gb: float, hours: float,
                       gpu: bool, node: Optional[str], name: str, note: str = "") -> Optional[dict]:
        """Submit a prepared job and record it: the Slurm job id is saved
        before anything else happens, so a restart finds the job instead of
        submitting it twice. None when it was not submitted (the run is then
        already marked failed)."""
        def fail(msg: str) -> None:
            self._fail_before_start(run_dir, job, key, msg)

        if key in self._cancel:
            self._remove_cluster_out(out)
            self._end_cancelled_before_start(key)
            return None
        self.state.update(key, detail="sending to the cluster")
        try:
            got = self._slurm().submit(
                script, cpus=cpus, mem_mib=int(mem_gb * 1024),
                minutes=max(1, int(round(hours * 60))), gpu=gpu, node=node, name=name)
        except slurm_backend.SlurmError as exc:
            if exc.uncertain:
                # It may be in the queue all the same. Never submit again on a
                # guess: say so, and leave the shared folder for whoever checks.
                fail(f"the cluster may or may not have taken this date ({exc}). Check the "
                     f"cluster queue for a job named {name} before analysing it again.")
            else:
                self._remove_cluster_out(out)
                fail(f"the cluster did not take this date: {exc}")
            return None
        job_id = str(got.get("job_id") or "")
        self.state.update(key, status="queued", slurm_job_id=job_id, slurm_token=token,
                          slurm_log=got.get("log"), slurm_out=str(out), worker=None,
                          slurm_sent_at=_now(),
                          detail="waiting in the cluster queue")
        with open(log_path, "w") as fh:
            fh.write(f"cluster job {job_id} ({token}), sent {_now()}\n")
            fh.write(note)
            fh.write(f"cluster job log: {got.get('log')}\n")
            fh.write("-" * 72 + "\n")
        LOG.info("%s: sent to the cluster as job %s (%s CPUs, %g GB%s%s)", run_dir.name, job_id,
                 cpus, mem_gb, ", one GPU" if gpu else "", f", on {node}" if node else "")
        self.on_event("queued", {"run": run_dir.name, "job": job, "slurm_job_id": job_id})
        return {"job_id": job_id, "token": token, "job_log": got.get("log") or ""}

    # -- the lanes that send one cluster job per well (WELL_JOBS) ----------- #
    # A well takes hours (Varda's checks at every stage), so a whole date does
    # not fit the cluster's 24-hour limit: each well is its own job, and the
    # date is done when every well is.
    NF_ACTIVE = ("queued", "running")
    # Cluster job names, so a person can tell the lanes apart in the queue.
    WELL_JOB_PREFIX = {JOB_NEXTFLOW: "mea-nf-", JOB_CUSTOM: "mea-cp-", JOB_AXON: "mea-ax-",
                       JOB_KILOSORT: "mea-ks-", JOB_LUPIN: "mea-lu-"}

    def _well_nodes(self, job: str, recipe: Optional[dict]) -> list[str]:
        """The computers a well's job may go to: the towers in nextflow_nodes
        for anything with a Nextflow step (the user, 2026-12-13), any cluster
        computer for a custom pipeline of MEA Orchestration's steps only and
        for axonal tracking (the user, 2026-12-22) and a chosen sorter."""
        cfg = self.cfg
        if job == JOB_AXON:
            return [n["node"] for n in cfg.axon_computers()]
        if job in SORTERS:
            return [n["node"] for n in cfg.sorting_computers()]
        if job == JOB_CUSTOM and recipe and not recipes.plan(recipe)["nextflow"]:
            return [n["node"] for n in cfg.slurm_nodes if n.get("node")]
        return [n for n in cfg.nextflow_nodes if n in nextflow_lane.TOWERS]

    def _nextflow_wells(self, run_dir: Path, job: str = JOB_NEXTFLOW,
                        recipe: Optional[dict] = None) -> dict[str, dict]:
        """Every well of the date's Network (or AxonTracking) recordings, by
        unit id, as nextflow_lane's PREPARE names them. Wells whose final
        bundle is already in the Nextflow results folder are done; for a
        custom pipeline, wells with complete results of the same recipe; for
        axonal tracking and a chosen sorter, wells with complete results.
        Reads only the well lists."""
        import h5py
        project, date = self.cfg.project_of(run_dir), run_dir.name
        base = Path(self.cfg.result_dir_for(run_dir, job))
        units: dict[str, dict] = {}
        for rec in find_recordings(run_dir, self.cfg.h5_glob, self.cfg.subfolder_for(job)):
            rel = rec.relative_to(run_dir)
            with h5py.File(rec, "r") as f:
                wells = sorted(f["wells"]) if "wells" in f else [None]      # MaxOne: no wells
                recs = {w: sorter_lane.recording_of(f, w) for w in wells} if job in SORTERS else {}
            for well in wells:
                unit = nextflow_lane.unit_name(project, date, rel.parts[0], rel.parts[-2], well or "")
                done = (custom_lane.complete_unit(base / recipe["folder"] / unit, unit) if job == JOB_CUSTOM
                        else axon_lane.complete_unit(base / unit, unit) if job == JOB_AXON
                        else sorter_lane.complete_well(base / sorter_lane.well_folder(str(rel), well), unit,
                                                       *self._double_counts(job)) if job in SORTERS
                        else nextflow_lane.complete_bundle(base / "bundles" / f"{unit}.exported", unit))
                units[unit] = {"rel": str(rel), "well": well, "status": "done" if done else "waiting",
                               **({"rec": recs[well]} if recs else {})}
        return units

    def _double_counts(self, job: str) -> tuple[float, float]:
        """The double-count limits this sorter runs with: Kilosort's for spikes
        (ms), Lupin's for units (part of the spikes)."""
        return ((self.cfg.kilosort_dup_fix_ms, 0.0) if job == JOB_KILOSORT
                else (0.0, self.cfg.lupin_repeat_share))

    def _wells_at_once(self, job: str) -> int:
        """How many of a date's wells may be on the cluster together."""
        cfg = self.cfg
        return max(1, cfg.axon_max_jobs if job == JOB_AXON else cfg.sorting_max_jobs if job in SORTERS
                   else cfg.nextflow_max_jobs)

    def _only_listed_wells(self, run_dir: Path, units: dict[str, dict]) -> tuple[dict[str, dict], str]:
        """The date's wells that nextflow_only_units names, and a line for the
        run's log. ValueError, for people to read, when the list cannot be
        used or names none of them."""
        path = self.cfg.nextflow_only_units
        if not path or not units:
            return units, ""
        listed = self.cfg.wells_to_sort()
        kept = {n: u for n, u in units.items() if n in listed}
        # Listed for this date but not in its recordings: most likely a typo.
        date = nextflow_lane.unit_name(self.cfg.project_of(run_dir), run_dir.name) + "_"
        unknown = sorted(n for n in listed if n.startswith(date) and n not in units)
        note = f"{len(kept)} of this date's {len(units)} well(s) are in the list of wells to sort ({path})."
        if unknown:
            note += f" Listed but not in its recordings: {', '.join(unknown)}."
        if not kept:
            raise ValueError(f"Nothing was sent: {note}")
        return kept, note

    def _submit_nextflow_well(self, run_dir: Path, unit: str, u: dict, node: Optional[str],
                              job: str = JOB_NEXTFLOW, recipe: Optional[dict] = None) -> dict:
        """Write one well's shared folder and submit its job, to the chosen
        computer: Nextflow's (nextflow_lane), a custom pipeline's (custom_lane,
        with its `recipe`), axonal tracking's (axon_lane) or a chosen sorter's
        (sorter_lane). Its job id is in what comes back; SlurmError when it
        was not (surely) taken."""
        cfg = self.cfg
        project = cfg.project_of(run_dir)
        nas = cfg.slurm_nas_here.rstrip("/")
        if node not in self._well_nodes(job, recipe):
            raise slurm_backend.SlurmError(f"{JOB_LABELS[job]} needs an available "
                                           f"{'cluster computer' if job in (JOB_AXON, *SORTERS) else 'lab tower'}.")
        token = slurm_backend.token_for(project[:60], run_dir.name[:30],
                                        self.WELL_JOB_PREFIX[job][4:6] + uuid.uuid4().hex[:10])
        out = self._cluster_out(token)
        try:
            if cfg.unsafe_nextflow_output(out):
                raise ValueError("The shared folder overlaps input data.")
            out.mkdir(parents=True)
        except (OSError, ValueError) as exc:
            raise slurm_backend.SlurmError(f"could not create a new job folder {out}: {exc}")
        ks4_image = str(Path(cfg.nextflow_root) / "containers" / "mea-ephys-kilosort4-cuda128.sif")
        gpu = True
        cpus, mem_gb, hours = ((cfg.axon_cpus, cfg.axon_mem_gb, cfg.axon_hours) if job == JOB_AXON
                               else (cfg.sorting_cpus, cfg.sorting_mem_gb, cfg.sorting_hours) if job in SORTERS
                               else (cfg.nextflow_cpus, cfg.nextflow_mem_gb, cfg.nextflow_hours))
        try:
            if job == JOB_AXON:
                axon_lane.write_lane_files(out)
                script = axon_lane.job_script(
                    token=token, project=project, date=run_dir.name, unit=unit, well=u["well"],
                    nodes=[n for n in cfg.slurm_nodes if n["node"] == node],
                    nas_rel=str(run_dir.relative_to(nas)), rel=u["rel"],
                    scratch_root=cfg.slurm_scratch_dir, results_root=cfg.slurm_results_dir,
                    axon_root=cfg.axon_root, hdf5_plugin_path=cfg.slurm_hdf5_plugin_path,
                    cpus=cpus, need_mib=int(cfg.axon_gpu_free_gb * 1024))
            elif job in SORTERS:
                gpu = job == JOB_KILOSORT
                dup_fix_ms, repeat_share = self._double_counts(job)
                sorter_lane.write_lane_files(
                    out, sorter=job, well=u["well"], rec=u.get("rec") or "rec0000",
                    args=sorter_lane.mea_args(cfg.driver_options), cpus=cpus, lupin_root=cfg.lupin_root,
                    need_mib=int(cfg.sorting_gpu_free_gb * 1024), wait_s=int(cfg.sorting_gpu_wait_minutes * 60),
                    dup_fix_ms=dup_fix_ms, repeat_share=repeat_share)
                script = sorter_lane.job_script(
                    token=token, project=project, date=run_dir.name, unit=unit, sorter=job, well=u["well"],
                    nodes=[n for n in cfg.slurm_nodes if n["node"] == node],
                    nas_rel=str(run_dir.relative_to(nas)), rel=u["rel"],
                    scratch_root=cfg.slurm_scratch_dir, results_root=cfg.slurm_results_dir,
                    hdf5_plugin_path=cfg.slurm_hdf5_plugin_path)
            elif job == JOB_CUSTOM:
                spec = custom_lane.spec(
                    project=project, date=run_dir.name, unit=unit, rel=u["rel"], well=u["well"],
                    recipe=recipe, cpus=cfg.nextflow_cpus, mem_gb=cfg.nextflow_mem_gb,
                    ks4_image=ks4_image, base_stage_args=list(cfg.nextflow_stage_args),
                    ks4_params=cfg.nextflow_ks4_params)
                gpu = spec["plan"]["gpu"]
                custom_lane.write_lane_files(
                    out, job_spec=spec, scratch_root=cfg.slurm_scratch_dir, token=token,
                    nextflow_root=cfg.nextflow_root, need_mib=int(cfg.nextflow_gpu_free_gb * 1024),
                    wait_s=int(cfg.nextflow_gpu_wait_minutes * 60))
                script = custom_lane.job_script(
                    token=token, project=project, date=run_dir.name, unit=unit, folder=recipe["folder"],
                    plan=spec["plan"], nodes=[n for n in cfg.slurm_nodes if n["node"] == node],
                    nas_rel=str(run_dir.relative_to(nas)), rel=u["rel"],
                    scratch_root=cfg.slurm_scratch_dir, results_root=cfg.slurm_results_dir,
                    nextflow_root=cfg.nextflow_root, hdf5_plugin_path=cfg.slurm_hdf5_plugin_path)
            else:
                spec = nextflow_lane.spec(
                    project=project, date=run_dir.name,
                    recordings=[{"rel": u["rel"], "wells": [u["well"]] if u["well"] else None}],
                    cpus=cfg.nextflow_cpus, mem_gb=cfg.nextflow_mem_gb, ks4_image=ks4_image,
                    stage_args=[*cfg.nextflow_stage_args, "--n_jobs", str(max(1, cfg.nextflow_cpus // 2))],
                    ks4_params=cfg.nextflow_ks4_params, ks4_batch_size=cfg.nextflow_ks4_batch_size or None)
                spec["run_id"] = unit
                nextflow_lane.write_lane_files(
                    out, job_spec=spec, scratch_root=cfg.slurm_scratch_dir, token=token,
                    nextflow_root=cfg.nextflow_root, need_mib=int(cfg.nextflow_gpu_free_gb * 1024),
                    wait_s=int(cfg.nextflow_gpu_wait_minutes * 60))
                script = nextflow_lane.job_script(
                    token=token, project=project, date=run_dir.name,
                    nodes=[n for n in cfg.slurm_nodes if n["node"] == node],
                    nas_rel=str(run_dir.relative_to(nas)), recordings=[u["rel"]],
                    scratch_root=cfg.slurm_scratch_dir, results_root=cfg.slurm_results_dir,
                    nextflow_root=cfg.nextflow_root, hdf5_plugin_path=cfg.slurm_hdf5_plugin_path)
        except (OSError, ValueError, KeyError) as exc:
            self._remove_cluster_out(out)
            raise slurm_backend.SlurmError(f"could not prepare the job's shared folder {out}: {exc}")
        try:
            got = self._slurm().submit(
                script, cpus=cpus, mem_mib=int(mem_gb * 1024),
                minutes=max(1, int(round(hours * 60))), gpu=gpu,
                node=node, name=f"{self.WELL_JOB_PREFIX[job]}{unit}"[:120])
        except slurm_backend.SlurmError as exc:
            if not exc.uncertain:
                self._remove_cluster_out(out)
            raise
        return {"job_id": str(got.get("job_id") or ""), "token": token, "sent_to": node,
                "job_log": got.get("log") or "", "offset": 0, "sent_at": _now()}

    def _run_nextflow(self, run_dir: Path, key: str, label: str, log_path: Path,
                      adopt: bool = False) -> bool:
        """See a date of one of the WELL_JOBS lanes through: one cluster job per
        well, at most _wells_at_once, each followed as a Network job is, its
        results copied here as it ends. True when left
        running at shutdown (a restart follows its wells again, `adopt`)."""
        cfg = self.cfg
        job = key.rsplit("::", 1)[-1]
        e = self.state.get(key)
        recipe = e.get("recipe") if job == JOB_CUSTOM else None
        units: dict = copy.deepcopy(e.get("nf_units") or {})
        picked = ""
        if not (adopt and units):
            problems = (cfg.custom_problems(recipe) if job == JOB_CUSTOM and recipe
                        else ["No custom pipeline was chosen for this date."] if job == JOB_CUSTOM
                        else cfg.axon_problems() if job == JOB_AXON
                        else cfg.sorting_problems((job,)) if job in SORTERS else cfg.nextflow_problems())
            nas = cfg.slurm_nas_here.rstrip("/")
            if not problems and not path_is_within(run_dir, nas):
                problems = [f"this date is not on the NAS ({nas}), so the cluster's computers cannot read it."]
            if not problems:
                try:
                    units = self._nextflow_wells(run_dir, job, recipe)
                    if job == JOB_NEXTFLOW:
                        units, picked = self._only_listed_wells(run_dir, units)
                except (OSError, KeyError) as exc:
                    problems = [f"could not list the wells of this date's recordings: {exc}"]
                except ValueError as exc:
                    problems = [str(exc)]
                if not problems and not units:
                    problems = [f"no {cfg.subfolder_for(job)} recordings to send to the cluster"]
            if problems:
                self._fail_before_start(run_dir, job, key, " ".join(problems))
                return False
            self.state.update(key, nf_units=copy.deepcopy(units), status="queued", started_at=None)
            done = sum(u["status"] == "done" for u in units.values())
            where = Path(cfg.result_dir_for(run_dir, job))
            what = f"Spike sorting with {JOB_LABELS[job]}" if job in SORTERS else JOB_LABELS[job]
            if recipe:
                where = where / recipe["folder"]
                what = f"Custom pipeline “{recipe['name']}” ({recipe.get('summary') or ''})"
            with open(log_path, "w") as fh:
                fh.write(f"{what}: {len(units)} well(s), one cluster job each"
                         + (f"; {done} already analysed, kept" if done else "")
                         + f". Results in {where}\n" + (f"{picked}\n" if picked else "")
                         + "-" * 72 + "\n")

        def say(line: str) -> None:
            with open(log_path, "a") as fh:
                fh.write(f"{datetime.now():%H:%M:%S} {line}\n")

        def unit_log(unit: str) -> Path:
            return log_path.with_name(f"{log_path.stem}.{unit}.log")

        client = self._slurm()
        poll = max(1, cfg.slurm_poll_seconds)
        stall_s = max(0, cfg.stall_minutes) * 60
        started = time.time()
        first_start = None
        reason: Optional[str] = None
        quiet: dict[str, tuple[int, float]] = {}
        while True:
            if (self._halt.is_set() or lifecycle.SHUTDOWN.is_set()) and self._cancel.get(key) != "stopped":
                LOG.info("%s: %s wells left running on the cluster; picked up again on restart",
                         run_dir.name, label)
                return True
            active = {n: u for n, u in units.items() if u["status"] in self.NF_ACTIVE}
            if reason is None and key in self._cancel:
                reason = ("taken off the queue by hand. Finished wells are kept."
                          if self._cancel[key] == "held" else "cancelled — stopped by hand. Finished wells are kept.")
                for n, u in active.items():
                    try:
                        client.cancel(u["job_id"])
                    except slurm_backend.SlurmError as exc:
                        LOG.warning("%s: cancelling %s job %s: %s", run_dir.name, label, u["job_id"], exc)
                    say(f"{n}: cancel asked for (job {u['job_id']})")
            # Send the next wells, each to a listed computer none of this
            # date's wells is on.
            if reason is None:
                for n, u in units.items():
                    if len(active) >= self._wells_at_once(job):
                        break
                    if u["status"] != "waiting":
                        continue
                    node = None
                    if self._well_nodes(job, recipe):
                        taken = {a.get("sent_to") for a in active.values()}
                        free = [c for c in self._well_nodes(job, recipe) if c not in taken]
                        if not free:
                            break
                        big_enough = set(self._well_nodes(job, recipe)) - set(u.get("too_small", ()))
                        node = next((c for c in free if c in big_enough or not big_enough), None)
                        if node is None:
                            continue        # its turn comes when a computer it has not tried is free
                    try:
                        u.update(self._submit_nextflow_well(run_dir, n, u, node, job, recipe), status="queued")
                    except slurm_backend.SlurmError as exc:
                        u.update(status="failed", error=(
                            f"the cluster may or may not have taken it ({exc}); check the cluster queue "
                            f"for a job named {self.WELL_JOB_PREFIX[job]}{n} before analysing it again"
                            if exc.uncertain
                            else f"the cluster did not take it: {exc}"))
                        say(f"{n}: not sent — {u['error']}")
                        continue
                    # The job id first, so a restart follows it instead of sending it twice.
                    self.state.update(key, nf_units=copy.deepcopy(units))
                    say(f"{n}: sent as cluster job {u['job_id']}" + (f" to {node}" if node else "")
                        + f" (log: {unit_log(n).name})")
                    active[n] = u
            # Follow the wells in flight.
            for n, u in list(active.items()):
                try:
                    st = client.status(u["job_id"])
                    u["lost"] = 0
                except slurm_backend.SlurmError as exc:
                    u["lost"] = int(u.get("lost") or 0) + 1
                    if not (self._cluster_out(u["token"]) / "exit_code").is_file() \
                            and u["lost"] < self.CLUSTER_LOST_AFTER:
                        continue
                    st = {"state": "COMPLETED" if (self._cluster_out(u["token"]) / "exit_code").is_file()
                          else "LOST", "error": str(exc)}
                state = (st.get("state") or "").split()[0].rstrip("+")
                node = st.get("nodes") if st.get("nodes") not in (None, "", "(null)", "None") else u.get("node")
                before = int(u.get("offset") or 0)
                u["offset"] = self._mirror_cluster_log(u["job_log"], unit_log(n), before)
                if job in (JOB_AXON, *SORTERS) and u["offset"] > before:
                    u["step"] = self._axon_step(unit_log(n), u["offset"] - before) or u.get("step")
                if state in slurm_backend.RUNNING and u["status"] != "running":
                    u.update(status="running", node=node, started_at=_now())
                    say(f"{n}: running on {node}")
                if state in slurm_backend.RUNNING and stall_s and not u.get("stalled"):
                    size, since = quiet.get(n, (-1, time.time()))
                    if u["offset"] != size:
                        quiet[n] = (u["offset"], time.time())
                    elif time.time() - since > stall_s:
                        u["stalled"] = f"no output for {_hms(time.time() - since)}; stopped as stuck"
                        say(f"{n}: {u['stalled']}")
                        try:
                            client.cancel(u["job_id"])
                        except slurm_backend.SlurmError:
                            pass
                if state in slurm_backend.TERMINAL or state == "LOST":
                    self._end_nextflow_well(run_dir, n, u, state, st, node, unit_log(n), say, job, recipe)
            progress = self._nextflow_progress(units)
            # Count from the first well that started, including after a restart.
            if first_start is None:
                first_start = min((u["started_at"] for u in units.values() if u.get("started_at")), default=None)
                if first_start:
                    progress["started_at"] = first_start
                    started = datetime.fromisoformat(first_start).timestamp()
            # A poll with no change should not add another identical history step.
            old = self.state.get(key)
            self.state.update(key, nf_units=copy.deepcopy(units),
                              **{k: v for k, v in progress.items() if old.get(k) != v})
            if not any(u["status"] in self.NF_ACTIVE or (u["status"] == "waiting" and reason is None)
                       for u in units.values()):
                break
            self._halt.wait(poll)

        failed = {n: u for n, u in units.items() if u["status"] == "failed"}
        left = [n for n, u in units.items() if u["status"] == "waiting"]
        stall = reason
        if not stall and failed:
            stall = (f"{len(failed)} of {len(units)} well(s) failed: "
                     + "; ".join(f"{n}: {u.get('error')}" for n, u in sorted(failed.items()))
                     + ". Finished wells are kept; queue the date again to retry the rest.")
        say(f"{len(units) - len(failed) - len(left)} of {len(units)} well(s) done"
            + (f", {len(failed)} failed" if failed else "") + (f", {len(left)} not sent" if left else ""))
        self._conclude(run_dir, job, key, label, 0 if not stall else 1, stall, log_path, started)
        return False

    @staticmethod
    def _axon_step(log: Path, new: int) -> Optional[str]:
        """The step named in the `new` bytes just added to a well's log (and
        the line they may have continued)."""
        try:
            with log.open("rb") as fh:
                fh.seek(max(0, log.stat().st_size - new - 200))
                return axon_lane.step_of(fh.read().decode(errors="replace"))
        except OSError:
            return None

    @staticmethod
    def _nextflow_progress(units: dict) -> dict:
        counts = {}
        for u in units.values():
            counts[u["status"]] = counts.get(u["status"], 0) + 1
        words = [f"{counts[s]} {w}" for s, w in (("done", "done"), ("running", "running"),
                 ("queued", "in the cluster queue"), ("waiting", "waiting"), ("failed", "failed"))
                 if counts.get(s)]
        return {"status": "running" if counts.get("running") else "queued",
                "detail": f"wells: {', '.join(words)}"}

    def _end_nextflow_well(self, run_dir: Path, unit: str, u: dict, state: str, st: dict,
                           node: Optional[str], log: Path, say: Callable[[str], None],
                           job: str = JOB_NEXTFLOW, recipe: Optional[dict] = None) -> None:
        """One well's job has ended: its outcome, and its results copied here."""
        out = self._cluster_out(u["token"])
        rc: Optional[int] = None
        try:
            rc = int((out / "exit_code").read_text().strip())
        except (OSError, ValueError):
            code = str(st.get("exit_code") or "")
            if state in ("COMPLETED", "FAILED") and code.split(":")[0].isdigit():
                rc = int(code.split(":")[0])
        self._sweep_left_scratch(run_dir, node, u["token"], log, rc)
        copied = self._pull_cluster_results(run_dir, out, job)
        base = Path(self.cfg.result_dir_for(run_dir, job))
        sorted_in = sorter_lane.well_folder(u["rel"], u["well"]) if job in SORTERS else ""
        complete = (lambda: custom_lane.complete_unit(base / recipe["folder"] / unit, unit)) \
            if job == JOB_CUSTOM else \
            (lambda: axon_lane.complete_unit(base / unit, unit)) if job == JOB_AXON else \
            (lambda: sorter_lane.complete_unit(base / sorted_in, unit)) if job in SORTERS else \
            (lambda: nextflow_lane.complete_bundle(base / "bundles" / f"{unit}.exported", unit))
        reports = (f"{recipe['folder']}/{unit}/logs/" if job == JOB_CUSTOM
                   else f"{unit}/run.log" if job == JOB_AXON
                   else f"{sorted_in}/run.log" if job in SORTERS else f"nextflow/{u['token']}/")
        error = None
        if u.get("stalled"):
            error = u["stalled"]
        elif state == "LOST" and rc is None:
            error = f"the cluster no longer knows job {u['job_id']}, and it left no outcome"
        elif rc in slurm_backend.EXIT_SAY:
            error = slurm_backend.EXIT_SAY[rc]
        elif job == JOB_CUSTOM and rc in custom_lane.EXIT_SAY:
            error = f"{custom_lane.EXIT_SAY[rc]} (logs: {reports})"
        elif job == JOB_AXON and rc in axon_lane.EXIT_SAY:
            error = f"{axon_lane.EXIT_SAY[rc]} (log: {reports})"
        elif job in SORTERS and rc in sorter_lane.EXIT_SAY:
            error = f"{sorter_lane.EXIT_SAY[rc]} (log: {reports})"
        elif rc in nextflow_lane.EXIT_SAY:
            error = nextflow_lane.EXIT_SAY[rc]
        elif state in slurm_backend.SAY_STATE:
            error = slurm_backend.SAY_STATE[state]
        elif state == "CANCELLED":
            error = "cancelled on the cluster"
        elif rc != 0:
            error = (f"the job stopped with exit code {rc} (log: {reports})" if job in (JOB_AXON, *SORTERS)
                     else f"Nextflow stopped with exit code {rc}; its reports are in {reports}")
            try:
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 65536))
                    tail = stream.read()
                    if b"Preprocessing incomplete" in tail:
                        error = (f"Nextflow could not prepare this well for spike sorting. "
                                 f"Check {reports}stage-errors.log.")
                    elif b"CUDA out of memory" in tail:
                        error = (f"The graphics card on {node} ran out of memory. "
                                 "Ask the Pipeline Maintaining Person to check the well before retrying. "
                                 f"Reports: {reports}")
            except OSError:
                pass
        if copied is None:
            error = f"results could not be copied from the cluster; they are kept in {out}" + (
                f" ({error})" if error else "")
        elif not error and not complete():
            error = f"{JOB_LABELS[job]} did not return a complete result for {unit}. Check the files in {out}."
        else:
            self._remove_cluster_out(out)
            if job == JOB_KILOSORT and rc == sorter_lane.EXIT_GPU_MEMORY:
                # A busy well can need more than a small card has: try the
                # date's other computers before giving up on it.
                u["too_small"] = sorted({*u.get("too_small", ()), u.get("sent_to") or node})
                if set(self._well_nodes(job, recipe)) - set(u["too_small"]):
                    u.update(status="waiting", error=None, returncode=rc, node=None, started_at=None, step=None)
                    say(f"{unit}: the graphics card on {node} ran out of memory; waiting for another computer")
                    return
                error = f"{sorter_lane.EXIT_SAY[rc]} on every computer ({', '.join(u['too_small'])}; log: {reports})"
        u.update(status="failed" if error else "done", error=error, completed_at=_now(),
                 returncode=rc, node=node)
        say(f"{unit}: {'failed — ' + error if error else 'done'}")

    def _mirror_cluster_log(self, job_log: str, log_path: Path, offset: int) -> int:
        """Append what the job wrote since `offset` to the run's log here."""
        try:
            with open(job_log, "rb") as src:
                src.seek(offset)
                chunk = src.read()
        except OSError:
            return offset
        if chunk:
            with open(log_path, "ab") as dst:
                dst.write(chunk)
        return offset + len(chunk)

    # How a cluster job was left: this server is shutting down and the job
    # runs on (a restart picks it up again); it ended and the run is
    # concluded; or the cluster's time limit stopped it and it is to be sent
    # again from where it stopped.
    DETACHED, ENDED, AGAIN = "detached", "ended", "again"
    # A date sent again after the time limit must finish wells: after this
    # many parts in a row that finished none, it is not sent again.
    CLUSTER_PARTS_WITHOUT_PROGRESS = 3

    def _see_cluster_job_through(self, run_dir: Path, job: str, key: str, label: str,
                                 log_path: Path, cmd: Optional[list[str]], sub: dict) -> bool:
        """Follow a cluster job, and every part sent after it, to the end.
        A date is too big for one job when the cluster's time limit stops it;
        each part keeps the wells finished before it. `cmd` sends the next
        part (None: never sent again). True when left running at shutdown."""
        # A redo starts every well again: a part after it would too, and
        # never get further. It ends at the limit as before.
        if cmd is not None and any(a.split("=", 1)[0] == "--force-restart" for a in cmd):
            cmd = None
        while True:
            outcome = self._follow_cluster(run_dir, job, key, label, log_path, **sub,
                                           may_continue=cmd is not None)
            if outcome != self.AGAIN:
                return outcome == self.DETACHED
            log_path = self._log_path_for(run_dir, job)
            self.state.update(key, log=str(log_path))
            sub = self._submit_to_cluster(run_dir, key, cmd, log_path)
            if sub is None:
                return False

    def _finished_wells(self, run_dir: Path) -> int:
        """Wells of this date with finished results here (their checkpoints)."""
        try:
            rows = checkpoints.read_checkpoints(self._output_roots_for(run_dir))
        except OSError:
            return 0
        return sum(1 for r in rows if r.get("status") == "complete")

    def _carry_on_past_time_limit(self, run_dir: Path, key: str, label: str) -> Optional[str]:
        """The cluster stopped this date at its time limit, and the wells it
        finished are here. None: send it again from there. Otherwise why not."""
        e = self.state.get(key)
        before = int(e.get("cluster_wells_at_submit") or 0)
        now = self._finished_wells(run_dir)
        idle = 0 if now > before else int(e.get("cluster_no_progress") or 0) + 1
        part = int(e.get("cluster_part") or 1)
        limit = f"{self.cfg.slurm_hours:g} h"
        if idle >= self.CLUSTER_PARTS_WITHOUT_PROGRESS:
            return (f"it reached the cluster's time limit ({limit}) {idle} times in a row without "
                    "finishing a well, so it was not sent again. Finished wells are kept.")
        self.state.update(key, cluster_part=part + 1, cluster_no_progress=idle,
                          detail=f"reached the cluster's time limit ({limit}) with {now} well(s) "
                                 f"finished; sent again to carry on (part {part + 1})")
        LOG.warning("%s [%s] reached the cluster's time limit (%s) with %d well(s) finished, "
                    "%d of them in this part; sending it again to carry on (part %d)",
                    run_dir.name, label, limit, now, now - before, part + 1)
        return None

    def _follow_cluster(self, run_dir: Path, job: str, key: str, label: str, log_path: Path,
                        job_id: str, token: str, job_log: str, offset: int = 0,
                        started: Optional[float] = None, may_continue: bool = False) -> str:
        """Follow a cluster job to its end, then bring its results here.

        Returns DETACHED when this server is shutting down and the job was
        left running (a restart picks it up again; the run is not ended),
        AGAIN when the cluster's time limit stopped it and `may_continue`
        lets it be sent again, and ENDED once the run is concluded."""
        client = self._slurm()
        poll = max(1, self.cfg.slurm_poll_seconds)
        stall_s = max(0, self.cfg.stall_minutes) * 60
        cap_s = max(0.0, self.cfg.max_runtime_hours) * 3600
        last_size, last_change = -1, time.time()
        state = node = None
        reason: Optional[str] = None       # why this server asked for a cancel
        cancel_sent = 0.0
        failures = 0
        lost = False
        st: dict = {}
        while True:
            if ((self._halt.is_set() or lifecycle.SHUTDOWN.is_set())
                    and self._cancel.get(key) != "stopped"):
                LOG.info("%s: left running on the cluster (job %s); picked up again on restart",
                         run_dir.name, job_id)
                return self.DETACHED
            if reason is None and key in self._cancel:
                reason = ("taken off the queue by hand. Finished wells are kept, so resuming "
                          "repeats only the well in flight." if self._cancel[key] == "held" else
                          "cancelled — stopped by hand. Finished wells are kept.")
            if reason and time.time() - cancel_sent > 60:
                try:
                    client.cancel(job_id)
                    LOG.warning("%s [%s] cancelling cluster job %s", run_dir.name, label, job_id)
                except slurm_backend.SlurmError as exc:
                    LOG.warning("%s: cancelling cluster job %s: %s", run_dir.name, job_id, exc)
                cancel_sent = time.time()
            try:
                st = client.status(job_id)
                failures = 0
            except slurm_backend.SlurmError as exc:
                failures += 1
                if (self._cluster_out(token) / "exit_code").is_file():
                    LOG.info("%s: job %s is no longer listed, but it wrote its outcome",
                             run_dir.name, job_id)
                    state = state or "COMPLETED"
                    break
                if failures >= self.CLUSTER_LOST_AFTER:
                    LOG.error("%s: lost track of cluster job %s: %s", run_dir.name, job_id, exc)
                    lost = True
                    break
                self._halt.wait(poll)
                continue
            state = (st.get("state") or "").split()[0].rstrip("+")
            node = st.get("nodes") if st.get("nodes") not in (None, "", "(null)", "None") else node
            if state in slurm_backend.TERMINAL:
                break
            if state in slurm_backend.PENDING:
                why = st.get("reason")
                self.state.update(key, status="queued", detail="waiting in the cluster queue"
                                  + (f" ({why})" if why and why != "None" else ""))
            else:
                if started is None:
                    started = time.time()
                    self.state.update(key, status="running", started_at=_now(), worker=node,
                                      detail=f"analysing on {node}")
                    self.on_event("running", {"run": run_dir.name, "job": job, "worker": node})
                    LOG.info("%s [%s] running on %s (cluster job %s)", run_dir.name, label,
                             node, job_id)
                offset = self._mirror_cluster_log(job_log, log_path, offset)
                self.state.update(key, slurm_log_offset=offset)
                now = time.time()
                if offset != last_size:
                    last_size, last_change = offset, now
                quiet, elapsed = now - last_change, now - started
                if not reason:
                    self.state.update(key, detail=f"running {_hms(elapsed)} · last log output "
                                                  f"{_hms(quiet)} ago")
                    if stall_s and quiet > stall_s:
                        reason = (f"no output for {_hms(quiet)} — the job was stopped as stuck "
                                  f"after running {_hms(elapsed)}.")
                    elif cap_s and elapsed > cap_s:
                        reason = (f"still running after {_hms(elapsed)}, past the "
                                  f"{self.cfg.max_runtime_hours:g}h limit — stopped.")
            self._halt.wait(poll)

        self._mirror_cluster_log(job_log, log_path, offset)
        if started is None:
            # Over between two looks: it ran all the same.
            self.state.update(key, worker=node, started_at=_now())
        started = started or time.time()
        out = self._cluster_out(token)
        rc: Optional[int] = None
        try:
            rc = int((out / "exit_code").read_text().strip())
        except (OSError, ValueError):
            # Ended before it could write its own: Slurm's "<code>:<signal>".
            code = "" if (lost or failures) else str(st.get("exit_code") or "")
            if state in ("COMPLETED", "FAILED") and code.split(":")[0].isdigit():
                rc = int(code.split(":")[0])
        if lifecycle.SHUTDOWN.is_set():
            # The job has ended; the next start finds it so and copies its results.
            LOG.info("%s: cluster job %s ended; its results are copied at the next start",
                     run_dir.name, job_id)
            return self.DETACHED
        self._sweep_left_scratch(run_dir, node, token, log_path, rc)
        self.state.update(key, detail="copying results from the cluster", slurm_state=state)
        copied = self._pull_cluster_results(run_dir, out, job)
        if copied is None and lifecycle.SHUTDOWN.is_set():
            # The copy was cut short, not refused: done again at the next start.
            return self.DETACHED
        if copied is not None:
            self._remove_cluster_out(out)
        if (may_continue and state == "TIMEOUT" and not reason and not lost
                and copied is not None and rc not in slurm_backend.EXIT_SAY
                and key not in self._cancel and not self._halt.is_set()
                and not lifecycle.SHUTDOWN.is_set()):
            reason = self._carry_on_past_time_limit(run_dir, key, label)
            if reason is None:
                return self.AGAIN

        stall = reason
        if lost and rc is None:
            stall = (f"the cluster no longer knows job {job_id}, and it left no outcome. "
                     "Whatever results it finished were copied here; analyse the date again "
                     "to finish it.")
        elif rc in slurm_backend.EXIT_SAY:
            stall = slurm_backend.EXIT_SAY[rc]
        elif job == JOB_NEXTFLOW and rc in nextflow_lane.EXIT_SAY:
            stall = nextflow_lane.EXIT_SAY[rc]
        elif job == JOB_CUSTOM and rc in custom_lane.EXIT_SAY:
            stall = custom_lane.EXIT_SAY[rc]
        elif not stall and state in slurm_backend.SAY_STATE:
            stall = slurm_backend.SAY_STATE[state] + ". Finished wells are kept."
        elif not stall and rc is None and state == "CANCELLED":
            stall = "cancelled on the cluster. Finished wells are kept."
        if copied is None:
            stall = (f"results could not be copied from the cluster; they are kept in {out}"
                     + (f" ({stall})" if stall else ""))
        if rc is None:
            rc = 0 if state == "COMPLETED" else -1
        self._conclude(run_dir, job, key, label, rc, stall, log_path, started)
        return self.ENDED

    def _sweep_left_scratch(self, run_dir: Path, node: Optional[str], token: str,
                            log_path: Path, rc: Optional[int]) -> None:
        """A job deletes its own scratch copy on every way out it controls. One
        Slurm killed outright (out of time or memory, or not stopping within
        30 s) cannot: then a small job deletes it on that computer."""
        try:
            with open(log_path, "rb") as fh:
                fh.seek(max(0, os.path.getsize(log_path) - (1 << 20)))
                tail = fh.read().decode(errors="replace")
        except OSError:
            tail = ""
        # A well tried again on another computer adds to the same log: only
        # what its last job wrote counts.
        _, started, tail = tail.rpartition("MEA-BENCH node=")
        if (not started or "scratch deleted" in tail
                or rc == slurm_backend.EXIT_COPY_RESULTS or not node):
            return
        try:
            script = slurm_backend.cleanup_script(token=token,
                                                  scratch_root=self.cfg.slurm_scratch_dir)
            got = self._slurm().submit(script, cpus=1, mem_mib=256, minutes=10, gpu=False,
                                       node=node, name=f"mea-cleanup-{run_dir.name}")
        except (ValueError, slurm_backend.SlurmError) as exc:
            LOG.warning("%s: the job did not delete its scratch copy on %s, and the clean-up "
                        "could not be sent (%s); it is %s/%s there", run_dir.name, node, exc,
                        self.cfg.slurm_scratch_dir, token)
            return
        LOG.info("%s: the job did not delete its scratch copy on %s; clean-up job %s sent",
                 run_dir.name, node, got.get("job_id"))

    def _pull_cluster_results(self, run_dir: Path, out: Path, job: str = JOB_NETWORK) -> Optional[int]:
        """Copy a job's results from the shared folder into the results
        folder here (its lane's own for one of WELL_JOBS) and check every file
        arrived. The number of files, or None when the copy failed (the shared
        copy is then kept)."""
        src = out / "results"
        files = slurm_backend.listing(src)
        if not files:
            return 0
        dest = Path(self.cfg.well_results_root(job) if job in WELL_JOBS else self.cfg.output_dir)
        try:
            self._mirror(src, dest)
        except SummaryError as exc:
            LOG.error("%s: could not add the project summary from %s to the one here: %s",
                      run_dir.name, src, exc)
            return None
        except (OSError, shutil.Error) as exc:
            # The check below decides: a copy can complain about something
            # other than the files (a folder it may not touch) and still have
            # copied all of them.
            LOG.warning("%s: the copy from %s reported a problem: %s", run_dir.name, src,
                        str(exc)[:300])
        # Summaries are merged, so they differ from the job's copy by design;
        # a file that was newer here was kept on purpose (RSYNC_ARGS).
        def arrived(rel: str, size: int) -> bool:
            try:
                here = (dest / rel).stat()
            except OSError:
                return False
            return here.st_size == size or here.st_mtime > (src / rel).stat().st_mtime
        missing = [rel for rel, size in files.items()
                   if not Path(rel).match(self.SUMMARY) and not arrived(rel, size)]
        if missing:
            LOG.error("%s: %d result file(s) did not arrive from %s, e.g. %s", run_dir.name,
                      len(missing), src, missing[0])
            return None
        LOG.info("%s: %d result file(s) copied from the cluster", run_dir.name, len(files))
        return len(files)

    def _remove_cluster_out(self, out: Path) -> None:
        """Delete a job's shared folder: only <cluster results>/<token>."""
        root = Path(self.cfg.slurm_results_dir)
        try:
            target = out.resolve()
            if (out.is_symlink() or target.parent != root.resolve() or self.cfg.unsafe_nextflow_output(target)
                    or not re.fullmatch(r"[A-Za-z0-9_.-]+", target.name)):
                LOG.error("Refusing to delete %s: not a job folder inside %s", out, root)
                return
            if any(target == r or r in target.parents or target in r.parents
                   for r in [Path(m) for m in network_mounts() if "mea-cluster" not in m]
                   + [x.resolve() for x in self.cfg.input_roots()]):
                LOG.error("Refusing to delete %s: it overlaps input data", out)
                return
            shutil.rmtree(target)
        except FileNotFoundError:
            pass
        except OSError as exc:
            LOG.warning("Could not delete the cluster job folder %s: %s", out, exc)

    def _adopt_cluster_jobs(self, entries: list[tuple[str, dict]]) -> None:
        """Jobs a previous run of this server left in the cluster: follow them
        again rather than submit them twice."""
        for key, e in entries:
            run_dir = Path(key.split("::")[0])
            job = e.get("job", JOB_NETWORK)
            # Its place in the order is kept only in memory: an old project's
            # date must still make way for people after the restart.
            with self._line_cv:
                if e.get("backfill"):
                    self._backfill.add(key)
                elif e.get("priority"):
                    self._priority.add(key)
            slot = self._slots.get(job)
            took = slot.acquire(blocking=False) if slot is not None else False
            LOG.info("%s: following cluster job %s again after the restart", run_dir.name,
                     e.get("slurm_job_id") or ", ".join(u["job_id"] for u in (e.get("nf_units") or {}).values()
                                                         if u.get("job_id") and u.get("status") in self.NF_ACTIVE))

            def follow(run_dir=run_dir, job=job, key=key, e=e, took=took):
                label = JOB_LABELS.get(job, job)
                detached = False
                with self._active_lock:
                    self._active[job] = self._active.get(job, 0) + 1
                try:
                    started = None
                    if e.get("started_at"):
                        try:
                            started = datetime.fromisoformat(e["started_at"]).timestamp()
                        except ValueError:
                            started = None
                    if job in WELL_JOBS:
                        detached = self._run_nextflow(
                            run_dir, key, label, Path(e.get("log") or self._log_path_for(run_dir, job)),
                            adopt=True)
                        return
                    cmd = shlex.split(e["command"]) if e.get("command") else None
                    detached = self._see_cluster_job_through(
                        run_dir, job, key, label,
                        Path(e.get("log") or self._log_path_for(run_dir, job)), cmd,
                        {"job_id": e["slurm_job_id"], "token": e["slurm_token"],
                         "job_log": e.get("slurm_log") or "",
                         "offset": int(e.get("slurm_log_offset") or 0), "started": started})
                except lifecycle.ShutdownCut:
                    detached = True          # its next part was not sent; the next start sends it
                except Exception as exc:  # noqa: BLE001
                    self.state.update(key, status="failed", completed_at=_now(), error=str(exc))
                    LOG.exception("%s: following cluster job %s raised", run_dir.name,
                                  e.get("slurm_job_id"))
                finally:
                    with self._active_lock:
                        self._active[job] = max(0, self._active.get(job, 1) - 1)
                    if took:
                        self._slots[job].release()
                    if not detached:
                        self._cancel.pop(key, None)
                        self._date_finished(key)

            threading.Thread(target=follow, name=f"mea-cluster-{run_dir.name}", daemon=True).start()

    def _fail_before_start(self, run_dir: Path, job: str, key: str, msg: str) -> None:
        self.state.update(key, status="failed", completed_at=_now(), error=msg)
        LOG.error("%s [%s] %s", run_dir.name, JOB_LABELS.get(job, job), msg)
        self.on_event("failed", {"run": run_dir.name, "job": job, "error": msg})
        self._ended_early(key)

    def _end_cancelled_before_start(self, key: str) -> bool:
        """Close a run that was cancelled before it started. False if it was not."""
        outcome = self._cancel.pop(key, None)
        if outcome is None:
            return False
        if outcome == "held":
            self.state.update(key, status="held", completed_at=_now(),
                              detail=self.HELD_DETAIL, error=None)
        elif outcome == "preempted":
            self.state.update(key, status="preempted", completed_at=_now(),
                              detail=self.PREEMPTED_DETAIL, error=None)
        else:
            self.state.update(key, status="failed", completed_at=_now(),
                              error="cancelled — stopped by hand before it started")
        self.on_event(outcome if outcome in ("held", "preempted") else "failed",
                      {"run": Path(key.split("::")[0]).name})
        self._ended_early(key)
        return True

    # -- queueing ------------------------------------------------------------ #
    TERMINAL = {"done", "failed"}

    def _jobs_for_lane(self, folder: Path, lane: str) -> list[str]:
        jobs = [j for j in self.jobs_for(folder) if j in LANES[lane]]
        for job in WELL_JOBS:
            if job in LANES[lane] and find_recordings(
                    folder, self.cfg.h5_glob, self.cfg.subfolder_for(job)):
                jobs.append(job)
        return jobs

    def inspect_folders(self, paths: list[str], lane: str = "standard",
                        recipe: Optional[dict] = None) -> list[dict]:
        """What would happen to each folder if it were queued now.

        Lets the UI show "already analysed" before anything is started, rather
        than silently skipping folders after the fact.
        """
        out: list[dict] = []
        listed: dict = {}
        for raw in paths:
            d = Path(true_case(raw, listed))
            row: dict[str, Any] = {"path": str(d), "name": d.name, "jobs": [],
                                   "exists": d.is_dir()}
            if not row["exists"]:
                row["note"] = "folder not found"
                out.append(row)
                continue
            jobs = self._jobs_for_lane(d, lane)
            if not jobs:
                row["note"] = "no recording found for the enabled analyses"
                out.append(row)
                continue
            for job in jobs:
                key = self.state_key(d.resolve(), job)
                st = self.state.status(key)
                prev = self.previous_analysis(d, job, recipe)
                row["jobs"].append({"job": job, "label": JOB_LABELS.get(job, job),
                                    "status": st or "new",
                                    "already_done": st in self.TERMINAL,
                                    "previous": prev,
                                    "analysed": bool(prev and prev["output_exists"]),
                                    "in_flight": self._in_flight_by(key)})
            out.append(row)
        return out

    def previous_analysis(self, run_dir: Path, job: str,
                          recipe: Optional[dict] = None) -> Optional[dict]:
        """The last finished analysis of this folder: who started it, when
        it finished, and where its results are (and whether they still are).
        None if it was never analysed to the end. A custom pipeline counts
        only with the same `recipe` (steps and settings): another recipe's
        results are no reason to skip the date."""
        key = self.state_key(Path(run_dir).resolve(), job)
        entry = self.state.get(key)
        prev = None
        if self.history is not None:
            try:
                prev = self.history.last_done(key)
            except Exception:  # noqa: BLE001
                prev = None
        if prev is None and entry.get("status") != "done":
            return None
        prev = prev or {}
        out = prev.get("output_dir") or entry.get("output_dir")
        if not out and job == JOB_NETWORK and (prev.get("settings") or {}).get("output_dir"):
            # Runs recorded before the results folder was: the settings they
            # ran with say where the results went.
            out = str(Path(prev["settings"]["output_dir"]) / Path(run_dir).parent.name
                      / Path(run_dir).name)
        out = out or self.cfg.result_dir_for(run_dir, job)
        exists = bool(out) and Path(out).is_dir()
        if exists and job == JOB_NEXTFLOW:
            # Reports alone can survive a failed copy. The dispatcher checks
            # each manifest in full when this date actually runs.
            bundles = Path(out) / "bundles"
            units = entry.get("nf_units") or {}
            exists = (all((bundles / f"{unit}.exported" / "bundle.json").is_file() for unit in units)
                      if units else any(bundles.glob("*.exported/bundle.json")))
        if exists and job == JOB_AXON:
            units = entry.get("nf_units") or {}
            exists = (all((Path(out) / unit / "done.json").is_file() for unit in units)
                      if units else any(Path(out).glob("*/done.json")))
        if exists and job in SORTERS:
            units = entry.get("nf_units") or {}
            exists = (all((Path(out) / sorter_lane.well_folder(u["rel"], u["well"]) / "done.json").is_file()
                          for u in units.values())
                      if units else any(Path(out).glob("*/*/*/*/done.json")))
        if job == JOB_CUSTOM:
            ran = (prev.get("settings") or {}).get("recipe") or entry.get("recipe") or {}
            if recipe is None or ran.get("folder") != recipes.folder_name(recipe):
                return None
            out = str(Path(out) / ran["folder"]) if out else out
            units = entry.get("nf_units") or {}
            exists = bool(out) and (all((Path(out) / unit / "done.json").is_file() for unit in units)
                                    if units else any(Path(out).glob("*/done.json")))
        return {"by": prev.get("started_by") or entry.get("started_by"),
                "email": prev.get("started_by_email") or entry.get("started_by_email"),
                "finished": prev.get("completed_at") or entry.get("completed_at"),
                "output": out, "output_exists": exists}

    def _in_flight_by(self, key: str) -> Optional[dict]:
        """Who started a run that is waiting or running now, if it is."""
        e = self.state.get(key)
        if e.get("status") not in self.IN_FLIGHT:
            return None
        return {"status": e.get("status"), "by": e.get("started_by"),
                "since": e.get("dispatched_at")}

    @staticmethod
    def _say_previous(prev: dict) -> str:
        who = f" by {prev['by']}" if prev.get("by") else ""
        when = f" on {prev['finished'][:10]}" if prev.get("finished") else ""
        return f"already analysed{who}{when} — the results are in {prev['output']}"

    def queue_folders(self, paths: list[str], rerun: bool = False,
                      on_complete: Optional[Callable[[dict], None]] = None,
                      user: Optional[dict] = None, priority: bool = False,
                      redo: bool = False, note: str = "", batch_id: Optional[str] = None,
                      earlier: frozenset = frozenset(), lane: str = "standard",
                      recipe: Optional[dict] = None) -> dict:
        """Queue folders for analysis, and track them as one batch.

        Folders already analysed are skipped unless `rerun` is asked for: a
        Network job is an hour of GPU time, so re-running one must be a choice
        rather than a side effect of selecting a folder twice. The skip says
        who analysed it and where the results are. A folder whose results have
        since been deleted counts as not analysed.

        A rerun keeps the wells that already have results and analyses the
        rest ("Finish the rest"); `redo` analyses every well again from the
        beginning ("Redo every well").

        `lane`: the Bench's own analyses ("standard"), Varda's Nextflow
        pipeline on the Network recordings ("nextflow"), both (LANES), a
        custom pipeline ("custom", with its `recipe`), axonal tracking of the
        AxonTracking recordings ("axon"), or spike sorting with "kilosort",
        "lupin" or both ("sorters").
        """
        if lane not in LANES:
            raise ValueError(f"unknown lane {lane!r}")
        if lane == "custom" and not recipe:
            raise ValueError("a custom pipeline needs its recipe")
        self.place_report_instructions()
        with self._queue_lock:
            return self._queue_folders(paths, rerun, on_complete, user, priority, redo, note,
                                       batch_id, earlier, lane, recipe)

    def _queue_folders(self, paths: list[str], rerun: bool,
                       on_complete: Optional[Callable[[dict], None]],
                       user: Optional[dict], priority: bool = False,
                       redo: bool = False, note: str = "", batch_id: Optional[str] = None,
                       earlier: frozenset = frozenset(), lane: str = "standard",
                       recipe: Optional[dict] = None) -> dict:
        """`batch_id` and `earlier`: a batch a restart cut short, carried on. Its
        jobs that ended before the restart (`earlier`) are still reported with it."""
        batch_id = batch_id or f"batch-{int(time.time())}-{len(self._batches) + 1}"
        queued: list[dict] = []
        skipped: list[dict] = []

        listed: dict = {}
        for raw in paths:
            d = Path(true_case(raw, listed))
            if not d.is_dir():
                skipped.append({"path": str(d), "reason": "folder not found"})
                continue
            jobs = self._jobs_for_lane(d, lane)
            if not jobs:
                skipped.append({"path": str(d),
                                "reason": "no recording for the enabled analyses"})
                continue
            for job in jobs:
                key = self.state_key(d.resolve(), job)
                status = self.state.status(key)
                ran = self.state.get(key).get("recipe") if job == JOB_CUSTOM else None
                if (ran and recipe and status in self.TERMINAL
                        and ran.get("folder") != recipes.folder_name(recipe)):
                    # Another pipeline's run, finished or failed: this one is new.
                    self.state.reset(key)
                    status = None
                if status in ("detected", "dispatched", "running", "queued"):
                    by = self.state.get(key).get("started_by")
                    skipped.append({"path": str(d), "job": job,
                                    "reason": f"already {status}"
                                              + (f" — started by {by}" if by else "")})
                    continue
                prev = self.previous_analysis(d, job, recipe)
                gone = bool(prev) and not prev["output_exists"]
                # Held, interrupted or waiting: this is the date's own unfinished
                # run being continued (Resume), not a repeat of an earlier one.
                resuming = status in ("held", "interrupted", "waiting", "preempted")
                if prev and not gone and not rerun and not resuming:
                    skipped.append({"path": str(d), "job": job, "previous": prev,
                                    "reason": self._say_previous(prev)})
                    continue
                if status == "failed" and not rerun:
                    skipped.append({"path": str(d), "job": job,
                                    "reason": "already failed"})
                    continue
                if (rerun or gone) and status is not None:
                    self.state.reset(key)
                queued.append({"path": str(d), "job": job, "key": key,
                               "name": d.name})

        if queued:
            with self._batch_lock:
                self._hand_queued.update(q["key"] for q in queued)
                # A batch carried on in more than one lane is still one batch.
                prior = self._batches.get(batch_id)
                prior = prior if prior and not prior["finished"] else {"keys": set(), "pending": set()}
                self._batches[batch_id] = {
                    "id": batch_id,
                    "keys": {q["key"] for q in queued} | set(earlier) | prior["keys"],
                    "pending": {q["key"] for q in queued} | prior["pending"],
                    "created_at": _now(),
                    "finished": False,
                    "on_complete": on_complete or self.on_batch_done,
                    "cfg": copy.deepcopy(self.cfg),
                }
            LOG.info("Queued %d job(s) as %s: %s", len(queued), batch_id,
                     ", ".join(sorted({q["name"] for q in queued})))
            for q in queued:
                self.dispatch(Path(q["path"]), q["job"], user=user, priority=priority,
                              redo=redo and q["job"] == JOB_NETWORK, batch=batch_id,
                              batch_report=bool(on_complete or self.on_batch_done),
                              detail=(note or "queued by hand") + (" as priority" if priority else "")
                              + (", every well from the beginning"
                                 if redo and q["job"] == JOB_NETWORK else ""),
                              recipe=recipe if q["job"] == JOB_CUSTOM else None)

        return {"batch": batch_id if queued else None,
                "queued": queued, "skipped": skipped}

    def _batch_finished(self, key: str) -> None:
        """Mark one job done within its batch; fire the hook on the last one."""
        ready: list[dict] = []
        with self._batch_lock:
            for batch in self._batches.values():
                if batch["finished"] or key not in batch["pending"]:
                    continue
                batch["pending"].discard(key)
                if not batch["pending"]:
                    batch["finished"] = True
                    batch["completed_at"] = _now()
                    ready.append(batch)
        for batch in ready:
            hook = None if batch.get("cancelled") else batch.get("on_complete")
            LOG.info("Batch %s complete (%d job(s))", batch["id"], len(batch["keys"]))
            self.on_event("batch_done", {"batch": batch["id"],
                                         "jobs": len(batch["keys"])})
            if hook:
                # Never let a reporting failure look like an analysis failure.
                try:
                    threading.Thread(target=self.with_cfg, args=(batch.get("cfg"), hook, batch),
                                     name=f"mea-{batch['id']}-report",
                                     daemon=True).start()
                except Exception:  # noqa: BLE001
                    LOG.exception("Could not start the batch-completion hook")

    def _ended_early(self, key: str) -> None:
        """Close a job that ended before it ran (not started, dry run,
        cancelled while waiting) within its batch.

        Such a job never reaches _date_finished, which is what lets go of a
        hand-queued key. Left in _hand_queued, the key swallowed the report of
        the next time the scan loop analysed that date on its own.
        """
        self._batch_finished(key)
        with self._batch_lock:
            self._hand_queued.discard(key)

    def _date_finished(self, key: str) -> None:
        """Announce a date the watcher analysed on its own once its last job
        has ended, so its report can be made. Dates queued by hand belong to a
        batch, which reports through its own hook when the whole batch ends."""
        with self._batch_lock:
            if key in self._hand_queued:
                self._hand_queued.discard(key)
                return
        if key.rsplit("::", 1)[-1] in WELL_JOBS:
            return
        folder = key.split("::")[0]
        entries = {k: e for k, e in self.state.all().items()
                   if k.split("::")[0] == folder and k.rsplit("::", 1)[-1] not in WELL_JOBS}
        if any(e.get("status") in self.IN_FLIGHT for e in entries.values()):
            return
        if not any(e.get("status") == "done" for e in entries.values()):
            return
        self.on_event("date_finished", {"folder": folder, "run": Path(folder).name})

    def batches(self) -> list[dict]:
        with self._batch_lock:
            return [{k: (sorted(v) if isinstance(v, set) else v)
                     for k, v in b.items() if k not in ("on_complete", "cfg")}
                    for b in self._batches.values()]

    # -- status for the UI --------------------------------------------------- #
    def snapshot(self) -> dict[str, Any]:
        runs = []
        for key, entry in self.state.all().items():
            # Old projects number in the thousands: once finished they are
            # listed on the Old projects page and in the run history, and
            # Progress keeps to what is running, waiting or paused.
            if entry.get("backfill") and entry.get("status") in ("done", "failed"):
                continue
            folder = key.split("::")[0]
            job = entry.get("job", JOB_NETWORK)
            runs.append({
                "path": key,
                "folder": folder,
                "run": entry.get("run", Path(folder).name),
                "job": job,
                "job_label": entry.get("job_label", JOB_LABELS.get(job, job)),
                **entry,
            })
        runs.sort(key=lambda r: (r.get("run", ""), r.get("job", "")))
        with self._line_cv:
            line = {job: list(keys) for job, keys in self._line.items()}
        for r in runs:
            keys = line.get(r["job"], [])
            if r.get("status") in ("dispatched", "queued") and r["path"] in keys:
                r["line_position"] = keys.index(r["path"]) + 1
        counts: dict[str, int] = {}
        by_job: dict[str, dict[str, int]] = {}
        for r in runs:
            st = r.get("status", "unknown")
            counts[st] = counts.get(st, 0) + 1
            by_job.setdefault(r["job"], {})[st] = by_job.setdefault(r["job"], {}).get(st, 0) + 1
        return {
            "running": self.is_running,
            "projects": self.projects_status(),
            "output_dir": self.cfg.output_dir,
            "activity_output_dir": self.cfg.activity_out,
            "enabled_jobs": self.cfg.enabled_jobs(),
            "active_jobs": dict(self._active),
            "executor": self.cfg.executor if self.cfg.run_network else "local",
            "limits": {JOB_NETWORK: (self.cfg.slurm_max_jobs if self.cfg.on_cluster(JOB_NETWORK)
                                     else self.cfg.max_concurrent_network),
                       JOB_ACTIVITY: self.cfg.max_concurrent_activity},
            "counts": counts,
            "counts_by_job": by_job,
            "runs": runs,
        }


# Whether this process has looked for jobs a previous server left running.
_LEFTOVERS_CHECKED = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hms(seconds: float) -> str:
    """A duration a person can read at a glance: 9m, 1h 12m, 2h."""
    s = int(max(0, seconds))
    h, m = s // 3600, (s % 3600) // 60
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h"
    if m:
        return f"{m}m"
    return f"{s}s"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--job-config", type=Path, default=None,
                   help="JSON job config written by the UI")
    p.add_argument("--mea-repo", default=None,
                   help="Path to the MEA-Analysis checkout (else $MEA_REPO, else ../MEA-Analysis)")
    p.add_argument("--watch-dir", type=Path, default=None, help="Input path to watch (read-only)")
    p.add_argument("--output-dir", type=Path, default=None, help="Pipeline output path")
    p.add_argument("--config", type=Path, default=None, help="mea_config.json passed to the driver")
    p.add_argument("--settle-seconds", type=int, default=None)
    p.add_argument("--poll-seconds", type=int, default=None)
    p.add_argument("--work-dir", type=Path, default=None, help="Where state + logs are written")
    p.add_argument("--no-finished-marker", action="store_true")
    p.add_argument("--once", action="store_true", help="Scan once and exit")
    p.add_argument("--dry-run", action="store_true", help="Detect and log, do not launch")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    repo = find_mea_repo(a.mea_repo)
    if repo:
        os.environ["MEA_REPO"] = str(repo)
    cfg = JobConfig.load(a.job_config) if a.job_config else JobConfig()
    if repo:
        cfg.driver = str(repo / "run_pipeline_driver.py")
    if a.watch_dir:
        cfg.add_watch(str(a.watch_dir))
    if a.output_dir:
        cfg.driver_options["output_dir"] = str(a.output_dir)
    if a.config:
        cfg.driver_options["config"] = str(a.config)
    if a.settle_seconds is not None:
        cfg.settle_seconds = a.settle_seconds
    if a.poll_seconds is not None:
        cfg.poll_seconds = a.poll_seconds
    if a.work_dir:
        cfg.work_dir = str(a.work_dir)
    if a.no_finished_marker:
        cfg.require_finished_marker = False
    if a.dry_run:
        cfg.dry_run = True

    errors = cfg.validate()
    if errors:
        raise SystemExit("Invalid configuration:\n  - " + "\n  - ".join(errors))

    watcher = Watcher(cfg)
    if a.once:
        # Two fingerprints separated by the FULL settle window, otherwise the
        # second scan can never conclude the folder is quiescent.
        watcher.scan_once()
        wait = cfg.settle_seconds + 1
        LOG.info("Waiting %ss for the settle window…", wait)
        time.sleep(wait)
        watcher.scan_once()
        LOG.info("-" * 60)
        for run in watcher.snapshot()["runs"]:
            LOG.info("%-12s %-11s %s", run.get("run"), run.get("status"), run.get("detail", ""))
        return

    watcher.start()
    try:
        while watcher.is_running:
            time.sleep(1)
    except KeyboardInterrupt:
        watcher.stop()


if __name__ == "__main__":
    main()
