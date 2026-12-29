#!/usr/bin/env python3
"""
FastAPI backend for the MEA pipeline control UI.

Serves the single-page frontend and exposes the watcher as a REST API:

    GET  /api/schema        every run_pipeline_driver.py option (drives the form)
    GET  /api/config        current saved job config
    POST /api/config        save job config (validates paths)
    POST /api/browse        list subdirectories of a server path (path picker)
    POST /api/preview       show the exact command that will be run
    GET  /api/status        watcher state + per-run status (polled by the UI)
    POST /api/watcher/start start watching
    POST /api/watcher/stop  stop watching
    POST /api/runs/reset    forget a run so it can be re-processed
    POST /api/runs/hold     take runs off the queue, keep them for later
    POST /api/queue/reset   clear the queue: stop everything unfinished, hold it
    GET  /api/runs/log      tail a run's pipeline log
    POST /api/requirements  save the AI report requirements (any time)
    POST /api/handoff       prepare an AI report handoff folder
    GET  /api/handoff       the last handoff prepared
    POST /api/login         sign in with a name and email (no password)
    POST /api/logout        sign out
    GET  /api/me            who is signed in
    GET  /api/audit         who did what, newest first

Every /api/ route needs a signed-in session (cookie), except signing in and
the report command's status check from this machine.

Run:
    pip install fastapi uvicorn
    python orchestration/api.py --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent))
from driver_schema import schema_for_ui, validate_options, default_options  # noqa: E402
from checkpoints import read_checkpoints, summarise  # noqa: E402
from mea_repo import (  # noqa: E402
    find_mea_repo, describe as describe_repo, report as report_repo,
    find_driver_python, check_python, required_imports,
)
import native_picker  # noqa: E402
from watcher import (  # noqa: E402
    JobConfig, Watcher, DEFAULT_WORK_DIR, JOB_AXON, JOB_CUSTOM, JOB_LABELS, JOB_NEXTFLOW, LANES,
    SORTERS, WELL_JOBS,
    check_watch_folder, find_recordings, has_finished_marker, list_h5, ListingTimeout,
    path_is_within, same_path, true_case,
)
import handoff  # noqa: E402
import backfill  # noqa: E402
import recipes  # noqa: E402
import first_look  # noqa: E402
import axon_lane  # noqa: E402
import sorter_lane  # noqa: E402
import lifecycle  # noqa: E402
from accounts import Accounts  # noqa: E402

LOG = logging.getLogger("mea.api")
HERE = Path(__file__).resolve().parent
FRONTEND = HERE / "static" / "index.html"


class RingLogHandler(logging.Handler):
    """Keeps recent log records in memory so the UI can stream watcher activity.

    Each record gets a monotonic sequence number; the client polls with the last
    sequence it saw and receives only what is new.
    """

    def __init__(self, maxlen: int = 2000):
        super().__init__()
        self.records: deque = deque(maxlen=maxlen)
        self.seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.seq += 1
            self.records.append({
                "seq": self.seq,
                "time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
            })
        except Exception:  # noqa: BLE001 - logging must never raise
            pass

    def since(self, seq: int, limit: int = 500) -> list[dict]:
        return [r for r in self.records if r["seq"] > seq][-limit:]


LOG_RING = RingLogHandler()

app = FastAPI(title="MEA Pipeline Control", version="1.0")
# /api/status is ~30 KB of JSON every two seconds, usually over an SSH tunnel.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

# --------------------------------------------------------------------------- #
# Process-wide state
# --------------------------------------------------------------------------- #
WORK_DIR = DEFAULT_WORK_DIR
CONFIG_PATH = WORK_DIR / "job.json"
_watcher: Optional[Watcher] = None
_events: list[dict] = []
# Old projects from the master sheet (backfill.py). One loop for the server;
# it fetches the current watcher on every pass, since saving can replace it.
_feeder: Optional[backfill.Feeder] = None
_feeder_lock = threading.Lock()


def get_feeder() -> backfill.Feeder:
    """The old-projects loop and its master database (not started here)."""
    global _feeder
    if _feeder is None:
        with _feeder_lock:
            if _feeder is None:
                _feeder = backfill.Feeder(get_watcher, backfill.MasterDB(WORK_DIR / "master.sqlite"))
    return _feeder

# --------------------------------------------------------------------------- #
# Who is using the page
# --------------------------------------------------------------------------- #
SESSION_COOKIE = "mea_session"
_accounts: Optional[Accounts] = None
_accounts_lock = threading.Lock()
# Open without signing in: the sign-in itself, and asking who is signed in.
OPEN_API = {"/api/login", "/api/logout", "/api/me"}
LOOPBACK = {"127.0.0.1", "::1", "localhost"}


_recipes: Optional[recipes.RecipeStore] = None
_recipes_lock = threading.Lock()


def get_recipes() -> recipes.RecipeStore:
    global _recipes
    with _recipes_lock:
        if _recipes is None:
            _recipes = recipes.RecipeStore(WORK_DIR / "recipes.sqlite")
        return _recipes


def get_accounts() -> Accounts:
    global _accounts
    with _accounts_lock:
        if _accounts is None:
            _accounts = Accounts(WORK_DIR / "users.sqlite")
        return _accounts


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Every API call names a signed-in person. The page itself and its
    files load without one, so the page can show the sign-in form."""
    path = request.url.path
    request.state.user = None
    if path.startswith("/api/") and path not in OPEN_API:
        user = get_accounts().user_for(request.cookies.get(SESSION_COOKIE))
        # The report command (report/make_report.py) asks this server, from
        # this machine, whether a date has finished.
        local_status = (path == "/api/status" and request.method == "GET"
                        and request.client is not None and request.client.host in LOOPBACK)
        if user is None and not local_status:
            return JSONResponse({"detail": "Please sign in."}, status_code=401)
        request.state.user = user
    return await call_next(request)


def _user(request: Request) -> Optional[dict]:
    return getattr(request.state, "user", None)


def _audit(request: Request, action: str, detail: str = "") -> None:
    """Record who did what, and say it in the activity feed."""
    user = _user(request)
    get_accounts().record(user, action, detail)
    LOG.info("%s: %s%s", (user or {}).get("name") or "someone", action,
             f" — {detail}" if detail else "")


def _dates(paths) -> str:
    names = sorted({Path(str(p).split("::")[0]).name for p in paths})
    return ", ".join(names[:12]) + (f" and {len(names) - 12} more" if len(names) > 12 else "")


def _record_event(kind: str, payload: dict) -> None:
    _events.append({"kind": kind, **payload})
    del _events[:-200]  # keep the last 200
    if kind == "date_finished" and payload.get("folder"):
        # A date the watcher picked up by itself; batches report through
        # their own hook. Never on the job's thread: a report takes a while.
        # Called on the job's thread: report with the settings it ran with.
        w = _watcher
        if w is not None:
            target, args = w.with_cfg, (w.cfg, _date_handoff, payload["folder"])
        else:
            target, args = _date_handoff, (payload["folder"],)
        threading.Thread(target=target, args=args, name="mea-date-report", daemon=True).start()


def load_job_config() -> JobConfig:
    """Saved intent + this machine's environment, resolved now.

    The driver path is always taken from the repo detected at startup, never
    from the saved file: a config written before the repos were split, or on a
    different machine, must not pin an interpreter or driver that does not
    exist here.
    """
    cfg = None
    if CONFIG_PATH.exists():
        try:
            cfg = JobConfig.load(CONFIG_PATH)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Could not load %s (%s); using defaults", CONFIG_PATH, exc)
    if cfg is None:
        cfg = JobConfig()

    cfg.work_dir = str(WORK_DIR)
    # config.env can name the pipeline's interpreter; the UI still overrides it.
    if not cfg.driver_python and os.environ.get("MEA_DRIVER_PYTHON"):
        cfg.driver_python = os.environ["MEA_DRIVER_PYTHON"]
    repo = find_mea_repo(os.environ.get("MEA_REPO"))
    if repo:
        driver = repo / "run_pipeline_driver.py"
        if str(driver) != cfg.driver:
            LOG.info("Driver resolved to %s", driver)
        cfg.driver = str(driver)
    return cfg


_watcher_lock = threading.Lock()


def get_watcher() -> Watcher:
    """The one Watcher for this process.

    The lock is not ceremony. FastAPI runs sync endpoints in a thread pool and
    the UI fires several requests the moment the page loads, so an unguarded
    "if None: create" let two threads each build a Watcher. Two watchers means
    two scan loops walking the same directory, two StateStores writing the same
    watcher_state.tmp — which raced and lost entries, so runs vanished from the
    UI — and every log line printed twice. Double-checked under the lock.
    """
    global _watcher
    if _watcher is None:
        with _watcher_lock:
            if _watcher is None:
                _watcher = Watcher(load_job_config(), on_event=_record_event)
    return _watcher


def get_watcher_unlocked() -> Watcher:
    """get_watcher() for a caller already holding _watcher_lock."""
    global _watcher
    if _watcher is None:
        _watcher = Watcher(load_job_config(), on_event=_record_event)
    return _watcher


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #
class ConfigPayload(BaseModel):
    # The watched projects are not part of this: they have their own calls
    # (/api/projects/...), so they can change while analyses run.
    driver_options: dict[str, Any] = {}
    h5_glob: str = "data.raw.h5"
    assay_subfolder: str = "Network"
    run_network: bool = True
    run_activity: bool = False
    activity_subfolder: str = "ActivityScan"
    activity_output_dir: str = ""
    activity_active_hz: float = 0.05
    activity_figures: bool = True
    max_concurrent_network: int = 1
    max_concurrent_activity: int = 2
    gpu_cooldown_seconds: int = 5
    queue_poll_seconds: int = 2
    settle_seconds: int = 600
    poll_seconds: int = 30
    require_finished_marker: bool = True
    skip_settle_for_existing: bool = False
    driver_python: str = ""
    ai_requirements: str = ""
    auto_handoff: bool = True
    nwb_convert: bool = False
    nwb_python: str = ""
    nwb_compression: str = "gzip"
    logs_in_output: bool = True
    stage_locally: bool = False
    scratch_dir: str = ""
    stage_min_free_gb: int = 200
    copy_input_first: bool = False
    dry_run: bool = False
    # Where Network analyses run. None keeps what is set: a page that does
    # not know about the cluster must not switch it off by saving.
    executor: Optional[str] = None
    slurm_nodes: Optional[list[dict[str, Any]]] = None
    slurm_nas_here: Optional[str] = None
    slurm_cpus: Optional[int] = None
    slurm_mem_gb: Optional[int] = None
    slurm_hours: Optional[float] = None
    slurm_max_jobs: Optional[int] = None
    slurm_gpu_node: Optional[str] = None
    # Old projects from the master sheet. None keeps what is set, as above.
    backfill_enabled: Optional[bool] = None
    backfill_sheet: Optional[str] = None
    backfill_min_free_gb: Optional[float] = None
    backfill_first: Optional[list[str]] = None
    backfill_skip: Optional[list[str]] = None
    # Varda's Nextflow pipeline for dates picked by hand. None keeps what is set.
    nextflow_enabled: Optional[bool] = None
    nextflow_output_dir: Optional[str] = None
    nextflow_max_jobs: Optional[int] = None
    # Custom pipelines (recipes) for dates picked by hand. None keeps what is set.
    custom_enabled: Optional[bool] = None
    custom_output_dir: Optional[str] = None
    # Axonal tracking for dates picked by hand. None keeps what is set.
    axon_enabled: Optional[bool] = None
    axon_output_dir: Optional[str] = None
    # Spike sorting with a chosen sorter for dates picked by hand. None keeps what is set.
    sorting_enabled: Optional[bool] = None
    sorting_output_dir: Optional[str] = None
    kilosort_dup_fix_ms: Optional[float] = None


CLUSTER_FIELDS = ("executor", "slurm_nodes", "slurm_nas_here", "slurm_cpus", "slurm_mem_gb",
                  "slurm_hours", "slurm_max_jobs", "slurm_gpu_node")
BACKFILL_FIELDS = ("backfill_enabled", "backfill_sheet", "backfill_min_free_gb",
                   "backfill_first", "backfill_skip")
NEXTFLOW_FIELDS = ("nextflow_enabled", "nextflow_output_dir", "nextflow_max_jobs",
                   "custom_enabled", "custom_output_dir", "axon_enabled", "axon_output_dir",
                   "sorting_enabled", "sorting_output_dir", "kilosort_dup_fix_ms")


class BrowsePayload(BaseModel):
    path: str = ""
    # Seconds to spend finding recordings in the folders listed. The picker
    # passes a few; Add recordings waits longer. None: no limit.
    budget: Optional[float] = None


class PickPayload(BaseModel):
    start: str = ""
    title: str = "Select folder"


class RunKeyPayload(BaseModel):
    path: str


class ResetAllPayload(BaseModel):
    # "failed" | "done" | "all" — what to forget in one go
    which: str = "failed"


class HoldPayload(BaseModel):
    paths: list[str] = []      # state keys, "<folder>::<job>"


class DismissPayload(BaseModel):
    paths: list[str] = []      # state keys, "<folder>::<job>"


class PriorityPayload(BaseModel):
    paths: list[str] = []      # state keys, "<folder>::<job>"
    priority: bool = True


class QueuePayload(BaseModel):
    folders: list[str] = []
    rerun: bool = False
    priority: bool = False     # ahead of every regular date still waiting
    redo: bool = False         # every well from the beginning, not only unfinished ones
    auto_handoff: Optional[bool] = None   # None = use the saved setting
    # "standard", "nextflow" (Varda's pipeline), "both", "custom", "axon", or
    # spike sorting with "kilosort", "lupin" or both of them ("sorters").
    lane: str = "standard"
    recipe_id: Optional[str] = None   # the saved custom pipeline, for lane "custom"
    # Resume or finish a custom pipeline's date with the recipe it was added
    # with (kept with the run), even if the saved one has changed since.
    keep_recipe: bool = False


# --------------------------------------------------------------------------- #
# Routes — schema & config
# --------------------------------------------------------------------------- #
@app.get("/api/schema")
def api_schema():
    return {"groups": schema_for_ui(), "defaults": default_options()}


# The lab's results disk: the main server's /mnt/MaxwellData_Backup, shared at
# the same path with both towers. MEA_OUTPUT_DIR overrides it on other machines.
DEFAULT_OUTPUT_DIR = "/mnt/MaxwellData_Backup/MEA_Analysis"


def _runtime_env() -> dict:
    """Detect containerization so the UI can warn about container-vs-host paths."""
    in_container = (
        Path("/.dockerenv").exists()
        or os.environ.get("MEA_REPO", "").startswith("/MEA_Analysis")
    )
    repo = find_mea_repo(os.environ.get("MEA_REPO"))
    return {
        "mea_repo": describe_repo(repo),
        "in_container": in_container,
        "suggested_input": os.environ.get("MEA_INPUT_DIR"),
        "suggested_output": os.environ.get("MEA_OUTPUT_DIR") or DEFAULT_OUTPUT_DIR,
    }


@app.get("/api/env")
def api_env():
    return _runtime_env()


@app.get("/api/config")
def api_get_config():
    cfg = get_watcher().cfg
    env = _runtime_env()
    # No results folder yet: start from the lab's results disk (or, inside a
    # container, its mount point) so nobody types a path that doesn't exist.
    if not cfg.driver_options.get("output_dir") and env["suggested_output"]:
        cfg.driver_options["output_dir"] = env["suggested_output"]
    return {
        "env": env,
        "watch_dirs": cfg.watch_dirs,
        "driver_options": cfg.driver_options,
        "h5_glob": cfg.h5_glob,
        "assay_subfolder": cfg.assay_subfolder,
        "run_network": cfg.run_network,
        "run_activity": cfg.run_activity,
        "activity_subfolder": cfg.activity_subfolder,
        "activity_output_dir": cfg.activity_output_dir,
        "activity_active_hz": cfg.activity_active_hz,
        "activity_figures": cfg.activity_figures,
        "max_concurrent_network": cfg.max_concurrent_network,
        "max_concurrent_activity": cfg.max_concurrent_activity,
        "gpu_cooldown_seconds": cfg.gpu_cooldown_seconds,
        "queue_poll_seconds": cfg.queue_poll_seconds,
        "settle_seconds": cfg.settle_seconds,
        "poll_seconds": cfg.poll_seconds,
        "require_finished_marker": cfg.require_finished_marker,
        "skip_settle_for_existing": cfg.skip_settle_for_existing,
        "driver_python": cfg.driver_python,
        "logs_in_output": cfg.logs_in_output,
        "stage_locally": cfg.stage_locally,
        "scratch_dir": cfg.scratch_dir,
        "stage_min_free_gb": cfg.stage_min_free_gb,
        "copy_input_first": cfg.copy_input_first,
        "dry_run": cfg.dry_run,
        "work_dir": cfg.work_dir,
        "ai_requirements": cfg.ai_requirements,
        "auto_handoff": cfg.auto_handoff,
        "nwb_convert": cfg.nwb_convert,
        "nwb_python": cfg.nwb_python,
        "nwb_compression": cfg.nwb_compression,
        **{k: getattr(cfg, k) for k in CLUSTER_FIELDS + BACKFILL_FIELDS + NEXTFLOW_FIELDS},
        "nextflow_only_units": cfg.nextflow_only_units,
        "nextflow_problems": cfg.nextflow_problems() if cfg.nextflow_enabled else [],
        "custom_problems": cfg.custom_problems() if cfg.custom_enabled else [],
        "axon_problems": cfg.axon_problems() if cfg.axon_enabled else [],
        "sorting_problems": cfg.sorting_problems() if cfg.sorting_enabled else [],
        "nextflow_import_ready": cfg.nextflow_import_ready,
        "slurm_client": cfg.slurm_client,
        "cluster_ready": os.access(cfg.slurm_client, os.X_OK),
    }


@app.post("/api/config")
def api_set_config(payload: ConfigPayload, request: Request):
    watcher = get_watcher()
    # Saving while someone else's dates are in line or running, or while the
    # watcher is watching, must not disturb them. Then the settings are taken
    # in place (Watcher.apply_config): those dates keep the settings they were
    # added with. Only when nothing is busy is the watcher replaced, as before.
    busy = sorted({e.get("run") or k for k, e in watcher.state.all().items()
                   if e.get("status") in ("dispatched", "queued", "running")})
    in_place = bool(busy) or watcher.is_running

    opt_errors = validate_options(payload.driver_options)
    if opt_errors:
        raise HTTPException(400, {"errors": opt_errors})

    opts = default_options()
    opts.update(payload.driver_options)

    cfg = JobConfig(
        driver_options=opts,
        h5_glob=payload.h5_glob,
        assay_subfolder=payload.assay_subfolder,
        run_network=payload.run_network,
        run_activity=payload.run_activity,
        activity_subfolder=payload.activity_subfolder,
        activity_output_dir=payload.activity_output_dir,
        activity_active_hz=payload.activity_active_hz,
        activity_figures=payload.activity_figures,
        max_concurrent_network=payload.max_concurrent_network,
        max_concurrent_activity=payload.max_concurrent_activity,
        gpu_cooldown_seconds=payload.gpu_cooldown_seconds,
        queue_poll_seconds=payload.queue_poll_seconds,
        settle_seconds=payload.settle_seconds,
        poll_seconds=payload.poll_seconds,
        require_finished_marker=payload.require_finished_marker,
        skip_settle_for_existing=payload.skip_settle_for_existing,
        driver_python=payload.driver_python,
        logs_in_output=payload.logs_in_output,
        stage_locally=payload.stage_locally,
        scratch_dir=payload.scratch_dir,
        stage_min_free_gb=payload.stage_min_free_gb,
        copy_input_first=payload.copy_input_first,
        work_dir=str(WORK_DIR),
        dry_run=payload.dry_run,
        ai_requirements=payload.ai_requirements,
        auto_handoff=payload.auto_handoff,
        nwb_convert=payload.nwb_convert,
        nwb_python=payload.nwb_python,
        nwb_compression=payload.nwb_compression if payload.nwb_compression in ("gzip", "maxwell") else "gzip",
    )
    # Some settings live only in job.json: the memory ceiling, the stall
    # watchdog, the run-time cap and the like. The page does not send them,
    # so building the config from the page alone put them back to their
    # defaults on every save. Keep what is set now.
    sent = (set(ConfigPayload.model_fields) - set(CLUSTER_FIELDS) - set(BACKFILL_FIELDS)
            - set(NEXTFLOW_FIELDS)) | {"work_dir"}
    for f in dataclasses.fields(JobConfig):
        if f.name not in sent:
            setattr(cfg, f.name, getattr(watcher.cfg, f.name))
    for k in CLUSTER_FIELDS + BACKFILL_FIELDS + NEXTFLOW_FIELDS:
        v = getattr(payload, k)
        if v is not None:
            setattr(cfg, k, v)
    cfg.backfill_sheet = (cfg.backfill_sheet or "").strip() or backfill.DEFAULT_SHEET
    cfg.backfill_min_free_gb = max(0.0, float(cfg.backfill_min_free_gb or 0))
    cfg.__post_init__()
    errors = cfg.validate()
    if errors:
        raise HTTPException(400, {"errors": errors})
    if busy:
        changed = [f for f in Watcher.SHARED_SETTINGS
                   if getattr(cfg, f) != getattr(watcher.cfg, f)]
        if changed:
            raise HTTPException(409, "How many analyses run at once, and where they run, can only be "
                                     "changed when nothing is in line or running "
                                     f"({', '.join(busy)}). Everything else can be saved now.")

    global _watcher
    with _watcher_lock:
        # The watched projects can change while this request runs (they have
        # their own calls, under this lock): take them as they are now.
        if _watcher is not None:
            cfg.watch_dirs = [dict(e) for e in _watcher.cfg.watch_dirs]
        cfg.save(CONFIG_PATH)
        if in_place:
            get_watcher_unlocked().apply_config(cfg)
            LOG.info("Settings saved while %s; dates already added keep their settings",
                     "analyses run" if busy else "watching")
        else:
            # Stop the old one first. Replacing the reference does not stop its
            # scan loop: that thread keeps walking the watch directory and keeps
            # its own StateStore, so the process ends up with two watchers writing
            # the same state file. Saving config from the UI is the ordinary way to
            # reach this line, which made it the ordinary way to get two.
            #
            # stop() ends the scan loop but deliberately leaves running jobs alone
            # — a Kilosort run mid-flight should survive a settings change.
            old, _watcher = _watcher, None
            if old is not None and old.is_running:
                LOG.info("Configuration changed — stopping the previous watcher")
                old.stop()
            _watcher = Watcher(cfg, on_event=_record_event)

    # "detected" is only ever produced by a dry run, and it counts as claimed —
    # so a run marked that way would never be analyzed for real. Clear those
    # entries when leaving dry-run mode, otherwise turning the switch off
    # appears to do nothing.
    cleared = 0
    if not cfg.dry_run:
        for key, entry in list(_watcher.state.all().items()):
            if entry.get("status") == "detected":
                _watcher.state.reset(key)
                cleared += 1
        if cleared:
            LOG.info("Dry run disabled — cleared %d detected run(s) for real analysis", cleared)

    _audit(request, "saved the settings",
           f"results {cfg.output_dir or '—'}; "
           f"analyses {', '.join(cfg.enabled_jobs()) or 'none'}; "
           f"network analyses run {'on the cluster' if cfg.on_cluster('network') else 'here'}; "
           f"old projects {'on' if cfg.backfill_enabled else 'off'}")
    get_feeder().wake()
    return {"ok": True, "saved_to": str(CONFIG_PATH), "cleared_detected": cleared}


# --------------------------------------------------------------------------- #
# Routes — helpers
# --------------------------------------------------------------------------- #
def _subfolders(p: Path) -> list[Path]:
    return sorted((c for c in p.iterdir() if c.is_dir() and not c.name.startswith(".")),
                  key=lambda c: c.name.lower())


def resolve_typed_path(raw: str) -> tuple[Path, str, str]:
    """The folder a typed path means, as (folder, filter, note).

    A path that exists is used as it is. Otherwise each part is completed when
    exactly one folder there starts with it (case ignored), so ``/mnt/ben/raw``
    finds ``/mnt/benshalom-nas/raw_data``. Where that is not possible, stop at
    the last folder that exists: ``filter`` is the part typed after it when
    several folders start with it, and ``note`` says what happened.
    """
    p = Path(raw.strip() or str(Path.home())).expanduser()
    if not p.is_absolute():
        p = Path.home() / p
    if p.exists():
        p = Path(true_case(p))
        return (p if p.is_dir() else p.parent), "", ""
    cur = Path(p.anchor)
    for part in p.parts[1:]:
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        if (cur / part).is_dir():
            cur = cur / part
            continue
        try:
            subs = _subfolders(cur)
        except OSError:
            subs = []
        low = part.lower()
        hits = [c for c in subs if c.name.lower() == low] or \
               [c for c in subs if c.name.lower().startswith(low)]
        if len(hits) == 1:
            cur = hits[0]
            continue
        if hits:
            return cur, part, f"Several folders here start with “{part}”. Pick one."
        return cur, "", f"There is no folder starting with “{part}” here, so this shows {cur}."
    return cur, "", ""


@app.post("/api/browse")
def api_browse(payload: BrowsePayload):
    """List subdirectories so the UI can offer a server-side path picker.

    Read-only. A typed path that does not exist is completed where it can be
    (see ``resolve_typed_path``) instead of refused.
    """
    p, filt, note = resolve_typed_path(payload.path)
    try:
        entries = _subfolders(p)
    except PermissionError:
        raise HTTPException(403, f"Permission denied: {p}")
    if filt:
        entries = [c for c in entries if c.name.lower().startswith(filt.lower())]

    cfg = get_watcher().cfg
    deadline = time.time() + payload.budget if payload.budget is not None else None
    items, unchecked = [], 0
    for c in entries:
        # One cached, depth-limited listing per folder answers all three
        # questions. This used to be up to four full rglob walks per child,
        # which over the NAS made the picker take minutes during a job.
        # Past the budget the rest are listed by name only: a folder holding
        # a whole lab's data takes a minute or more to walk.
        try:
            found = list_h5(c, cfg.h5_glob, deadline=deadline)
        except ListingTimeout:
            unchecked += 1
            items.append({"name": c.name, "path": str(c), "is_run": None,
                          "recordings": None, "finished": None})
            continue
        except OSError:
            found = []
        recs = [r for r in found if not cfg.assay_subfolder or cfg.assay_subfolder in r.parts]
        rec = recs[0] if recs else (found[0] if found else None)
        items.append({
            "name": c.name,
            "path": str(c),
            "is_run": rec is not None,
            "recordings": len(recs) or (1 if rec else 0),
            "finished": (has_finished_marker(c, cfg.h5_glob, cfg.assay_subfolder,
                                             listing=found)
                         if rec is not None else None),
        })
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None,
            "entries": items, "note": note, "unchecked": unchecked}


class PythonPayload(BaseModel):
    python: str = ""


@app.post("/api/driver-python")
def api_driver_python(payload: PythonPayload):
    """Check whether an interpreter can actually run the pipeline.

    The orchestration virtualenv deliberately lacks pandas/torch/kilosort, so
    launching the driver with it fails at `import pandas`. This reports which
    dependencies a candidate interpreter is missing, before a run is started.
    """
    watcher = get_watcher()
    repo = Path(watcher.cfg.driver).parent if watcher.cfg.driver else None
    if payload.python:
        res = check_python(payload.python)
        res["source"] = "configured"
        return res
    return find_driver_python(repo)


@app.get("/api/picker")
def api_picker_status():
    """Whether a desktop folder chooser can be used on this machine."""
    return native_picker.describe()


@app.post("/api/picker")
def api_pick(payload: PickPayload):
    """Open the desktop folder chooser and return the chosen path.

    Blocks until the dialog is dismissed. The dialog appears on the *server's*
    display, so this is only useful when the browser is on the same machine.
    """
    info = native_picker.describe()
    if not info["available"]:
        raise HTTPException(400, info["reason"] or "No folder chooser available")
    LOG.info("Opening %s folder chooser…", info["tool"])
    path = native_picker.choose_directory(payload.start, payload.title)
    if not path:
        return {"cancelled": True, "path": None}
    LOG.info("Folder chosen: %s", path)
    return {"cancelled": False, "path": path, "is_dir": Path(path).is_dir()}


@app.post("/api/preview")
def api_preview(payload: ConfigPayload):
    """Show the exact command(s) the watcher will execute for a detected run.

    Mirrors the full payload — including which analyses are enabled — so the
    preview matches what actually runs. Returns one command per enabled
    analysis, since the two are dispatched independently.
    """
    import shlex

    opts = default_options()
    opts.update(payload.driver_options)
    live = get_watcher()
    cfg = JobConfig(
        watch_dirs=live.cfg.watch_dirs,
        driver_options=opts,
        h5_glob=payload.h5_glob,
        assay_subfolder=payload.assay_subfolder,
        run_network=payload.run_network,
        run_activity=payload.run_activity,
        activity_subfolder=payload.activity_subfolder,
        activity_output_dir=payload.activity_output_dir,
        activity_active_hz=payload.activity_active_hz,
        activity_figures=payload.activity_figures,
        work_dir=str(WORK_DIR),
        nwb_convert=payload.nwb_convert,
        nwb_python=payload.nwb_python,
        nwb_compression=payload.nwb_compression,
        driver_python=payload.driver_python,
        stage_locally=payload.stage_locally,
        scratch_dir=payload.scratch_dir,
    )
    probe = Watcher(cfg, on_event=lambda *_: None, reconcile=False)

    # Never walk the whole input tree to draw a preview. Reuse what the live
    # watcher already found for the same folder; otherwise look at one
    # recording folder, which is all an example command needs.
    candidates: list = []
    if live._cand_cache:
        candidates = list(live._cand_cache[1])
    else:
        for root in cfg.watched():
            if candidates or not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    jobs = probe.jobs_for(child)
                    if jobs:
                        candidates = [(child, jobs)]
                        break
    first = cfg.watched()
    sample, jobs = (candidates[0] if candidates
                    else ((first[0] if first else Path("/path/to/project")) / "000000",
                          cfg.enabled_jobs()))

    commands = [
        {"job": job,
         "job_label": JOB_LABELS.get(job, job),
         "command": " ".join(shlex.quote(c) for c in probe.build_command(sample, job))}
        for job in jobs
    ]
    return {
        "detected_runs": [d.name for d, _ in candidates],
        "example_run": sample.name,
        "enabled_jobs": cfg.enabled_jobs(),
        "commands": commands,
        # Kept for older clients; first enabled analysis.
        "command": commands[0]["command"] if commands else "",
    }


# --------------------------------------------------------------------------- #
# Routes — watcher control & status
# --------------------------------------------------------------------------- #
@app.post("/api/watcher/start")
def api_start(request: Request, hold_interrupted: bool = False):
    """Start watching. Interrupted runs are picked up again unless
    ``hold_interrupted`` asks for them to be put on hold first. Dates found
    while watching are recorded as started by whoever started watching."""
    watcher = get_watcher()
    errors = watcher.cfg.validate_watching()
    if errors:
        raise HTTPException(400, {"errors": errors})
    was = watcher.is_running
    watcher.start(hold_interrupted=hold_interrupted, user=_user(request))
    if not was:
        _audit(request, "started watching for new recordings",
               ", ".join(r.name for r in watcher.cfg.watched())
               + (" (interrupted dates kept on hold)" if hold_interrupted else ""))
    return {"ok": True, "running": watcher.is_running}


@app.post("/api/watcher/stop")
def api_stop(request: Request, cancel_running: bool = False):
    """Stop scanning, and optionally cancel work already in flight.

    Plain stop leaves running drivers alone, which is right when settings are
    being changed mid-run. It is wrong when the operator wants the machine
    quiet: the jobs carry on for hours and the only recourse was killing
    processes from a terminal — which orphans the per-well subprocesses and
    causes the stray-process problem.
    """
    watcher = get_watcher()
    if cancel_running:
        # "Quiet" includes old projects: none starts again until someone
        # presses Carry on, on the Old projects page.
        get_feeder().pause(f"{(_user(request) or {}).get('name') or 'someone'} (Stop all)")
        result = watcher.cancel_all()
        _audit(request, "stopped all analyses", _dates(result["runs"]) or "nothing was running")
        return {"ok": True, "running": watcher.is_running, **result}
    watcher.stop()
    _audit(request, "paused watching")
    return {"ok": True, "running": watcher.is_running, "cancelled": 0}


# --------------------------------------------------------------------------- #
# Routes — watched projects
# --------------------------------------------------------------------------- #
class ProjectPayload(BaseModel):
    path: str
    paused: Optional[bool] = None


def _project_problems(cfg: JobConfig, path: str) -> list[str]:
    """Why a folder cannot be added to the watched projects."""
    problems = []
    for e in cfg.watch_dirs:
        if same_path(e["path"], path):
            problems.append(f"{Path(path).name} is already being watched"
                            + (f" (added by {e['added_by']})" if e.get("added_by") else "")
                            + (" — it is paused; resume it instead" if e.get("paused") else "") + ".")
        elif path_is_within(path, e["path"]):
            problems.append(f"This folder is inside {e['path']}, which is already watched.")
        elif path_is_within(e["path"], path):
            problems.append(f"This folder contains {e['path']}, which is already watched.")
    # Recordings are only read: nothing written or deleted may overlap them.
    for name, w in cfg.write_paths().items():
        if w and (path_is_within(w, path) or path_is_within(path, w)):
            problems.append(f"The {name.lower()} ({w}) overlaps this folder. Recordings are "
                            "read-only, so it cannot be inside a watched project, nor the "
                            "other way round.")
    return problems


def _changed_projects(watcher: Watcher) -> None:
    watcher.cfg.save(CONFIG_PATH)
    watcher.forget_candidates()
    watcher.candidate_runs()          # list the folders again, in the background


@app.get("/api/projects")
def api_projects():
    return {"projects": get_watcher().projects_status()}


@app.post("/api/projects/check")
def api_project_check(payload: ProjectPayload):
    """What a folder is, before adding it: a project, the lab folder, the
    outer project folder or a date. Only lists folders."""
    cfg = get_watcher().cfg
    path = payload.path.strip()
    # A partly typed path that leads to exactly one folder is checked as that.
    if path and not Path(path).expanduser().exists():
        done, filt, note = resolve_typed_path(path)
        if not filt and not note:
            path = str(done)
    elif path:
        path = true_case(path).rstrip("/")
    res = check_watch_folder(path)
    problems = _project_problems(cfg, path) if res["kind"] != "missing" else []
    return {**res, "path": path, "problems": problems,
            "ok": res["ok"] and not problems}


@app.post("/api/projects/add")
def api_project_add(payload: ProjectPayload, request: Request):
    """Watch another project. Allowed while analyses run: its dates join the
    same queue."""
    path = true_case(payload.path.strip()).rstrip("/") if payload.path.strip() else ""
    res = check_watch_folder(path)
    with _watcher_lock:
        watcher = get_watcher_unlocked()
        problems = ([] if not res["ok"] else _project_problems(watcher.cfg, path))
        if not res["ok"] or problems:
            raise HTTPException(400, {"errors": [res["say"]] if not res["ok"] else problems,
                                      "suggestions": res.get("suggestions", [])})
        entry = watcher.cfg.add_watch(path, _user(request))
        _changed_projects(watcher)
    _audit(request, "added a project to watch", f"{Path(path).name} ({path})")
    return {"ok": True, "project": entry, "check": res}


def _owner_note(e: dict, request: Request) -> str:
    me = (_user(request) or {}).get("email")
    by = e.get("added_by")
    return f" — added by {by}" if by and e.get("added_by_email") != me else ""


def _forget_waiting(watcher: Watcher, path: str) -> int:
    """Drop the project's dates that were only waiting for their copy to
    finish. Nothing else updates them once the project is not watched, and
    the next scan finds them again when it is."""
    n = 0
    for key, e in watcher.state.all().items():
        if e.get("status") == "waiting" and path_is_within(key.split("::")[0], path):
            watcher.state.reset(key)
            n += 1
    return n


@app.post("/api/projects/pause")
def api_project_pause(payload: ProjectPayload, request: Request):
    """Stop or resume watching one project. Analyses already queued or
    running carry on; finished results are untouched."""
    paused = True if payload.paused is None else payload.paused
    with _watcher_lock:
        watcher = get_watcher_unlocked()
        e = watcher.cfg.watch_entry(payload.path)
        if e is None:
            raise HTTPException(404, f"{payload.path} is not a watched project.")
        if not paused:
            res = check_watch_folder(e["path"])
            if res["kind"] == "missing":
                raise HTTPException(400, res["say"])
        e["paused"] = paused
        dropped = _forget_waiting(watcher, e["path"]) if paused else 0
        _changed_projects(watcher)
    _audit(request, ("paused" if paused else "resumed") + " watching a project",
           Path(e["path"]).name + _owner_note(e, request))
    return {"ok": True, "project": e, "waiting_dropped": dropped}


@app.post("/api/projects/remove")
def api_project_remove(payload: ProjectPayload, request: Request):
    """Stop watching a project and take it off the list. Its recordings,
    results and history are not touched, and it can be added again."""
    with _watcher_lock:
        watcher = get_watcher_unlocked()
        e = watcher.cfg.watch_entry(payload.path)
        if e is None:
            raise HTTPException(404, f"{payload.path} is not a watched project.")
        watcher.cfg.watch_dirs.remove(e)
        dropped = _forget_waiting(watcher, e["path"])
        _changed_projects(watcher)
    _audit(request, "removed a project from the watch list",
           Path(e["path"]).name + _owner_note(e, request))
    return {"ok": True, "project": e, "waiting_dropped": dropped}


# --------------------------------------------------------------------------- #
# The Slurm cluster
# --------------------------------------------------------------------------- #
class ClusterCheckPayload(BaseModel):
    slurm_nodes: list[dict[str, Any]] = []
    slurm_nas_here: str = ""


@app.post("/api/cluster/check")
def api_cluster_check(payload: ClusterCheckPayload):
    """Check that each cluster computer can run a date, as the compute
    account: its Python and MEA-Analysis, the NAS, the MaxWell plugin, the
    shared folders, and decoding one recording. One small job per computer
    (2 CPUs, a few minutes, no GPU unless spike sorting is on); waits up to
    four minutes for them. Only reads, apart from two empty test folders."""
    import slurm_backend
    w = get_watcher()
    cfg = w.cfg
    nodes = [slurm_backend.clean_node(n) for n in payload.slurm_nodes if n.get("node")]
    here = payload.slurm_nas_here.rstrip("/") or cfg.slurm_nas_here
    server = []
    problems = slurm_backend.node_problems(nodes)
    server.append({"what": "Settings", "ok": not problems,
                   "say": " ".join(problems) or f"{len(nodes)} computer(s) listed."})
    client_ok = os.access(cfg.slurm_client, os.X_OK)
    server.append({"what": "Cluster client", "ok": client_ok,
                   "say": f"{cfg.slurm_client} is installed." if client_ok else
                          f"{cfg.slurm_client} is not installed on this machine."})
    res = Path(cfg.slurm_results_dir)
    probe_dir = res if res.is_dir() else res.parent
    can_write = probe_dir.is_dir() and os.access(probe_dir, os.W_OK)
    server.append({"what": "Shared results folder", "ok": can_write,
                   "say": f"This server can write to {probe_dir}." if can_write else
                          f"This server cannot write to {probe_dir}. It must run in the lab-jobs "
                          "group: restart it from a fresh login after being added."})
    if here and not Path(here).is_dir():
        server.append({"what": "NAS here", "ok": False, "say": f"{here} is not a folder on this machine."})
    if not all(s["ok"] for s in server):
        return {"ok": False, "server": server, "nodes": []}
    try:
        res.mkdir(exist_ok=True)
    except OSError:
        pass
    # One recording to decode: the newest date of a watched project on the NAS.
    sample = ""
    for root in cfg.watched():
        if not path_is_within(root, here):
            continue
        try:
            dates = sorted((d for d in root.iterdir() if d.is_dir()), reverse=True)[:5]
        except OSError:
            continue
        for d in dates:
            recs = find_recordings(d, cfg.h5_glob, cfg.subfolder_for("network"))
            if recs:
                sample = str(min(recs, key=lambda r: r.stat().st_size).relative_to(here))
                break
        if sample:
            break
    sorting = not cfg.driver_options.get("skip_spikesorting")
    repo = Path(cfg.driver).parent if cfg.driver else None
    try:
        imports = list(required_imports(repo)) if repo and repo.is_dir() else []
    except Exception:  # noqa: BLE001
        imports = []
    imports = imports or ["numpy", "h5py", "spikeinterface"]
    script = slurm_backend.check_script(
        nodes=nodes, sample_rel=sample, results_root=cfg.slurm_results_dir,
        scratch_root=cfg.slurm_scratch_dir, hdf5_plugin_path=cfg.slurm_hdf5_plugin_path,
        sorting=sorting, imports=imports)
    client = slurm_backend.SlurmClient(cfg.slurm_client)
    jobs = {}
    out = []
    for n in nodes:
        try:
            got = client.submit(script, cpus=2, mem_mib=4096, minutes=5, gpu=sorting,
                                node=n["node"], name="mea-check")
            jobs[n["node"]] = got["job_id"]
        except slurm_backend.SlurmError as exc:
            out.append({"node": n["node"], "ok": False, "state": "not sent",
                        "steps": [{"what": "submit", "ok": False, "say": str(exc)}]})
    deadline = time.time() + 240
    pending = dict(jobs)
    states: dict[str, dict] = {}
    while pending and time.time() < deadline:
        for node, jid in list(pending.items()):
            try:
                st = client.status(jid)
            except slurm_backend.SlurmError:
                continue
            states[node] = st
            if (st.get("state") or "").split()[0].rstrip("+") in slurm_backend.TERMINAL:
                pending.pop(node)
        if pending:
            time.sleep(3)
    for node, jid in jobs.items():
        st = states.get(node, {})
        if node in pending:
            try:
                client.cancel(jid)
            except slurm_backend.SlurmError:
                pass
            out.append({"node": node, "ok": False, "state": st.get("state") or "?", "job_id": jid,
                        "steps": [{"what": "queue", "ok": False,
                                   "say": "did not run within four minutes (the computer is busy "
                                          f"or down: {st.get('reason') or 'no reason given'}); "
                                          "the check was cancelled."}]})
            continue
        try:
            text = client.logs(jid).get("text", "")
        except slurm_backend.SlurmError as exc:
            text = ""
            LOG.warning("Cluster check on %s: no log (%s)", node, exc)
        steps = slurm_backend.parse_check(text)
        ok = bool(steps) and all(s["ok"] for s in steps) and st.get("state") == "COMPLETED"
        out.append({"node": node, "ok": ok, "state": st.get("state"), "job_id": jid, "steps": steps
                    or [{"what": "output", "ok": False, "say": "the check printed nothing"}]})
    order = [n["node"] for n in nodes]
    out.sort(key=lambda r: order.index(r["node"]) if r["node"] in order else 99)
    return {"ok": bool(out) and all(r["ok"] for r in out), "server": server, "nodes": out,
            "sample": sample}


@app.get("/api/status")
def api_status():
    watcher = get_watcher()
    snap = watcher.snapshot()
    snap["events"] = _events[-25:]
    # None while the first directory scan is still running. Kept distinct from
    # [] so the UI can say "scanning" rather than "nothing found" — on a slow
    # network mount that first walk takes a minute or more.
    found = watcher.candidate_runs()
    snap["candidates"] = None if found is None else [c.name for c in found]
    snap["scanning"] = found is None
    # How many jobs a Start would resume, so the UI can say so beforehand
    # rather than the operator watching the whole previous queue reappear.
    snap["resumable"] = len(watcher.resumable())
    # Where the bench itself runs (Activity scans run here), and which page
    # is current, so a page loaded before an update can say it is out of date.
    snap["host"] = socket.gethostname()
    snap["app_version"] = _app_version()
    # Each row's run in the history, so the UI can open its detail page.
    if watcher.history is not None:
        for r in snap.get("runs", []):
            try:
                r["run_id"] = watcher.history.current_run_id(r["path"])
            except Exception:  # noqa: BLE001
                r["run_id"] = None
    return snap


# --------------------------------------------------------------------------- #
# Dashboard: history, run detail, system health, overview
# --------------------------------------------------------------------------- #
from rundetail import (MAXWELL_PAGE, estimate, expected_wells_cached,  # noqa: E402
                       outputs as run_outputs, parse_log_file)
from history import HEARTBEAT as RUN_HEARTBEAT, TERMINAL as RUN_TERMINAL  # noqa: E402
from monitor import SystemMonitor  # noqa: E402

_monitor: Optional[SystemMonitor] = None
_monitor_lock = threading.Lock()


def get_monitor() -> SystemMonitor:
    global _monitor
    with _monitor_lock:
        if _monitor is None:
            def paths() -> dict[str, str]:
                w = get_watcher()
                cfg = w.cfg
                return {"Output disk": cfg.output_dir or "",
                        "Fast disk": str(w._scratch_root().parent) if cfg.stage_locally else "",
                        "Recordings (NAS)": str((cfg.watched() or [""])[0]),
                        "Work folder": str(WORK_DIR)}
            _monitor = SystemMonitor(paths, own_pids=lambda: set(get_watcher()._own_pids))
        return _monitor


def _seconds_since(iso: Optional[str]) -> Optional[float]:
    if not iso:
        return None
    try:
        return time.time() - datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _live_detail(status: Optional[str], detail: Optional[str]) -> Optional[str]:
    """The watcher's current note on a run in flight. Why it was queued stops
    being news once it is running."""
    if status not in ("running", "dispatched", "queued") or not detail:
        return None
    if status == "running" and (detail.startswith("queued") or RUN_HEARTBEAT.match(detail)):
        return None
    return detail


def _run_detail(run: dict, light: bool = False) -> dict:
    """A history run plus what its log, the recordings and the output folder say."""
    w = get_watcher()
    status = run.get("status")
    finished = status in RUN_TERMINAL
    is_current = w.history is not None and w.history.current_run_id(run["key"]) == run["id"]
    state = w.state.get(run["key"]) if is_current else {}
    parsed = parse_log_file(run.get("log"), run.get("job") or "network", finished)
    elapsed = run.get("duration_s")
    if elapsed is None and status in ("running",):
        elapsed = _seconds_since(run.get("started_at"))
    progress = None
    if (run.get("job") == "network") and parsed and "counts" in parsed:
        exp = expected_wells_cached(run["folder"], w.cfg.assay_subfolder or "Network")
        progress = estimate(parsed, (exp or {}).get("total") or 0, elapsed)
        progress["expected_known"] = exp is not None
    if run.get("job") in WELL_JOBS and state.get("nf_units"):
        units = list(state["nf_units"].values())
        done = sum(u["status"] == "done" for u in units)
        progress = {"done": done, "total": len(units), "fraction": done / len(units), "expected_known": True}
    out = {**run, "is_current": is_current, "elapsed_s": round(elapsed) if elapsed else elapsed,
           "live_detail": _live_detail(status, state.get("detail")),
           "last_output_age_s": round(time.time() - parsed["log_mtime"]) if parsed else None,
           "progress": progress}
    if light:
        out["counts"] = (parsed or {}).get("counts")
        out["conversion_summary"] = (parsed or {}).get("conversion_summary")
        return out
    out["log_summary"] = parsed
    if run.get("job") in WELL_JOBS:
        out_dir = run.get("output_dir")
        recipe = (run.get("settings") or {}).get("recipe") if isinstance(run.get("settings"), dict) else None
        if run.get("job") == JOB_CUSTOM and out_dir and recipe:
            out_dir = str(Path(out_dir) / recipe["folder"])
        out["outputs"] = run_outputs(out_dir, run["folder"], run["job"], run.get("log"), [])
        return out
    try:
        reports = api_reports()["reports"]
    except Exception:  # noqa: BLE001
        reports = []
    out["outputs"] = run_outputs(w.cfg.output_dir, run["folder"], run.get("job") or "network",
                                 run.get("log"), reports)
    return out


# --------------------------------------------------------------------------- #
# Routes — old projects (master sheet)
# --------------------------------------------------------------------------- #
class BackfillPathsPayload(BaseModel):
    paths: list[str] = []


@app.get("/api/backfill")
def api_backfill():
    """The old projects: counts, what runs now, what comes next, problems."""
    return get_feeder().summary(get_watcher())


@app.get("/api/backfill/dates")
def api_backfill_dates(state: str = "", q: str = "", limit: int = 200, offset: int = 0,
                       newest: bool = False, sheet: str = ""):
    return get_feeder().db.list(state=state, q=q.strip(), limit=max(1, min(limit, 1000)),
                                offset=max(0, offset), newest=newest, sheet=sheet.strip())


@app.post("/api/backfill/read")
def api_backfill_read(request: Request):
    """Read the master sheet again now (it is re-read by itself when it changes)."""
    started = get_feeder().read_sheet_now(background=True)
    if started:
        _audit(request, "read the master sheet again")
    return {"ok": True, "started": started}


@app.post("/api/backfill/retry")
def api_backfill_retry(payload: BackfillPathsPayload, request: Request):
    """Failed old dates back in line, after the cause has been fixed."""
    n = get_feeder().db.retry(payload.paths)
    if n:
        _audit(request, "put old dates back in line", _dates(payload.paths))
        get_feeder().wake()
    return {"ok": True, "requeued": n}


class BackfillProjectPayload(BaseModel):
    name: str                  # the project as the master sheet names it
    order: str = "normal"      # "first" | "skip" | "normal"


@app.get("/api/backfill/projects")
def api_backfill_projects():
    cfg = get_watcher().cfg
    first, skip = set(cfg.backfill_first), set(cfg.backfill_skip)
    return {"projects": [{**p, "order": "first" if p["name"] in first else
                          "skip" if p["name"] in skip else "normal"}
                         for p in get_feeder().db.projects()]}


@app.post("/api/backfill/project")
def api_backfill_project(payload: BackfillProjectPayload, request: Request):
    """Do a project's old dates before the rest, leave them out, or neither."""
    name = payload.name.strip()
    if not name or payload.order not in ("first", "skip", "normal"):
        raise HTTPException(400, "Give a project name and first, skip or normal.")
    with _watcher_lock:
        cfg = get_watcher_unlocked().cfg
        cfg.backfill_first = [n for n in cfg.backfill_first if n != name]
        cfg.backfill_skip = [n for n in cfg.backfill_skip if n != name]
        if payload.order == "first":
            cfg.backfill_first.append(name)
        elif payload.order == "skip":
            cfg.backfill_skip.append(name)
        cfg.save(CONFIG_PATH)
    _audit(request, {"first": "put an old project first", "skip": "left out an old project",
                     "normal": "put an old project back in its place"}[payload.order], name)
    get_feeder().wake()
    return {"ok": True, "first": cfg.backfill_first, "skip": cfg.backfill_skip}


@app.post("/api/backfill/carry-on")
def api_backfill_carry_on(request: Request):
    """Undo the pause Stop all put on old projects."""
    get_feeder().carry_on()
    _audit(request, "let old projects carry on")
    return {"ok": True}


@app.get("/api/history")
def api_history(project: str = "", job: str = "", status: str = "", date: str = "",
                limit: int = 50, offset: int = 0):
    w = get_watcher()
    if w.history is None:
        return {"total": 0, "runs": [], "projects": [], "unavailable": True}
    return w.history.list(project=project, job=job, status=status, date=date,
                          limit=max(1, min(limit, 500)), offset=max(0, offset))


@app.get("/api/history/{run_id}")
def api_history_run(run_id: str):
    w = get_watcher()
    run = w.history.get(run_id) if w.history is not None else None
    if not run:
        raise HTTPException(404, "No such run")
    return _run_detail(run)


@app.get("/api/system")
def api_system():
    return get_monitor().snapshot()


def _failure_mark(entry: dict) -> str:
    """Which failure a dismissal was for: a later failure of the same date has
    another time and comes back to Needs attention."""
    return f"{entry.get('completed_at') or ''}|{(entry.get('error') or '')[:200]}"


@app.get("/api/overview")
def api_overview():
    """Everything the dashboard landing view needs, in one request."""
    w = get_watcher()
    snap = w.snapshot()
    runs = snap.get("runs", [])
    running, attention = [], []
    # Master Sheet (old projects) runs are listed apart from people's.
    master_running, master_paused = [], []
    stall_min = int(getattr(w.cfg, "stall_minutes", 120) or 0)      # 0: watchdog off
    stall_s = max(60, (stall_min or 120) * 60)
    hist = w.history
    for r in runs:
        rid = hist.current_run_id(r["path"]) if hist else None
        if r.get("backfill") and r.get("status") == "preempted":
            master_paused.append({"project": Path(r["folder"]).parent.name, "date": r["run"],
                                  "job": r.get("job"), "detail": r.get("detail")})
        if r.get("status") == "running" and rid:
            d = _run_detail(hist.get(rid), light=True)
            (master_running if r.get("backfill") else running).append(d)
            age = d.get("last_output_age_s")
            # Jobs per well send heartbeats to each well’s log, not the date log.
            if r.get("job") not in WELL_JOBS and age is not None and age > stall_s / 2:
                attention.append({"level": "warn", "kind": "quiet", "run_id": rid,
                                  "project": d["project"], "date": d["date"], "job": d["job"],
                                  "text": f"No new log output for {age // 60} min — may be stuck"
                                          + (f" (stopped automatically after {stall_min} min)."
                                             if stall_min else ".")})
        elif r.get("status") == "failed" and r.get("dismissed") != _failure_mark(r):
            attention.append({"level": "bad", "kind": "failed", "run_id": rid, "path": r["path"],
                              "project": Path(r["folder"]).parent.name, "date": r["run"],
                              "job": r.get("job"),
                              "text": (r.get("error") or "Failed").splitlines()[0][:200]})
    sysw = (get_monitor().snapshot().get("warnings") or [])
    for x in sysw:
        attention.append({**x, "kind": "system"})
    recent = hist.list(status="done,failed,interrupted", limit=10)["runs"] if hist else []
    counts: dict[str, int] = {}
    for r in runs:
        counts[r.get("status") or "unknown"] = counts.get(r.get("status") or "unknown", 0) + 1
    return {"running": running, "attention": attention, "recent": recent, "counts": counts,
            "watching": snap.get("running"), "active_jobs": snap.get("active_jobs"),
            "limits": snap.get("limits"), "projects": snap.get("projects", []),
            "executor": snap.get("executor"), "master": _master_brief(w, master_running, master_paused)}


def _master_brief(w: Watcher, running: list, paused: list) -> Optional[dict]:
    """The Master Sheet part of the Dashboard. None when this process has no
    old-projects loop (it is started by main()); a fault here must not take
    the rest of the Dashboard with it."""
    if _feeder is None:
        return None
    try:
        return {**_feeder.brief(w), "running": running, "paused": paused}
    except Exception:  # noqa: BLE001
        LOG.exception("Could not summarise the Master Sheet for the Dashboard")
        return None


@app.get("/api/gpu")
def api_gpu(refresh: bool = False):
    """Whether spike sorting can actually run right now.

    The answer is cached after the first call because the probe starts a
    process and imports torch; pass ``?refresh=true`` after fixing the machine.
    """
    watcher = get_watcher()
    return watcher.check_gpu(force=refresh)


@app.post("/api/runs/reset")
def api_reset(payload: RunKeyPayload, request: Request):
    """Forget a run so it can be processed again.

    State is keyed ``<folder>::<job>`` but the settle-window fingerprint cache is
    keyed by folder alone. Clearing only the state entry would leave a stale
    fingerprint whose timestamp already satisfies the settle window, so the run
    would be declared stable immediately instead of being re-observed.
    """
    watcher = get_watcher()
    watcher.state.reset(payload.path)
    if watcher.history is not None:
        watcher.history.close_open(payload.path, "cleared by hand")
    folder = payload.path.split("::")[0]
    watcher._prints.pop(folder, None)
    watcher._prints.pop(payload.path, None)   # tolerate a bare folder path
    _audit(request, "cleared a run so it can be analysed again", payload.path)
    return {"ok": True, "cleared_fingerprint_for": folder}


@app.post("/api/runs/hold")
def api_hold(payload: HoldPayload, request: Request):
    """Take runs off the queue and keep them for later (status "held").

    Waiting runs leave the queue, running ones are stopped, interrupted ones
    are marked. A held run starts again only when its folder is queued again.
    """
    if not payload.paths:
        raise HTTPException(400, "Choose at least one run.")
    res = get_watcher().hold(payload.paths)
    _audit(request, "put on hold", _dates(payload.paths))
    return {"ok": True, **res}


@app.post("/api/attention/dismiss")
def api_dismiss(payload: DismissPayload, request: Request):
    """Take failed runs off Needs attention. Nothing is deleted or analysed
    again: the run keeps its status, results and history."""
    if not payload.paths:
        raise HTTPException(400, "Choose at least one run.")
    st = get_watcher().state
    done = []
    for key in payload.paths:
        e = st.get(key)
        if e.get("status") == "failed":
            st.update(key, dismissed=_failure_mark(e))
            done.append(key)
    if done:
        _audit(request, "dismissed from Needs attention", _dates(done))
    return {"ok": True, "dismissed": done}


@app.post("/api/runs/priority")
def api_priority(payload: PriorityPayload, request: Request):
    """Move waiting runs into the priority line, or back to the regular one.
    Running runs are not touched: a priority run waits for the next free slot."""
    if not payload.paths:
        raise HTTPException(400, "Choose at least one run.")
    changed = get_watcher().set_priority(payload.paths, payload.priority)
    if changed:
        _audit(request, "made priority" if payload.priority else "made regular again",
               _dates(changed))
    return {"ok": True, "changed": changed}


@app.post("/api/queue/reset")
def api_queue_reset(request: Request):
    """Clear the queue: stop watching, stop running analyses, and put every
    unfinished run on hold. Finished results are not touched."""
    res = get_watcher().reset_queue()
    _audit(request, "reset the queue",
           _dates(res["stopping"] + res["removed"] + res["held"]) or "nothing was waiting")
    return {"ok": True, **res}


@app.post("/api/runs/reset-all")
def api_reset_all(payload: ResetAllPayload, request: Request):
    """Forget many runs at once, so a fresh start is one click.

    Anything still in flight is left alone: clearing a running job would let the
    watcher re-dispatch the same folder while the first process still holds the
    GPU. Those are reported back rather than silently skipped.
    """
    if payload.which not in ("failed", "done", "all"):
        raise HTTPException(400, f"Unknown selection: {payload.which}")

    watcher = get_watcher()
    in_flight = {"dispatched", "running", "queued", "detected"}
    cleared, skipped = [], []
    for key, entry in list(watcher.state.all().items()):
        status = entry.get("status")
        if status in in_flight:
            skipped.append({"run": entry.get("run") or key, "status": status})
            continue
        if payload.which != "all" and status != payload.which:
            continue
        watcher.state.reset(key)
        folder = key.split("::")[0]
        watcher._prints.pop(folder, None)
        cleared.append(entry.get("run") or key)

    LOG.info("Cleared %d run(s) [%s]%s", len(cleared), payload.which,
             f", {len(skipped)} still running" if skipped else "")
    _audit(request, f"cleared {len(cleared)} {payload.which} run(s)", _dates(cleared))
    return {"ok": True, "cleared": len(cleared), "runs": sorted(set(cleared)),
            "skipped": skipped}


@app.get("/api/runs/log")
def api_log(path: str, tail: int = 400):
    """Read a pipeline log.

    Restricted to the watcher's log directories and the logs of runs in the
    history. The UI is unauthenticated by
    design, so an unrestricted path parameter here would be an arbitrary
    file-read primitive for anyone who can reach the port.
    """
    watcher = get_watcher()
    # Logs may live in the work dir or beside the results, so several roots are
    # allowed — but still only these, never an arbitrary path.
    roots = []
    for candidate in (watcher.log_dir, watcher.cfg.output_dir, watcher.cfg.activity_out):
        if candidate:
            try:
                roots.append(Path(candidate).resolve())
            except OSError:
                pass
    try:
        p = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "Log not found")

    # A run's own log stays readable after the output folder setting changes:
    # the history recorded exactly which file each run wrote.
    known = watcher.history is not None and watcher.history.knows_log(path, str(p))
    if not known and not any(p == r or r in p.parents for r in roots):
        LOG.warning("Rejected log read outside %s: %s", roots, p)
        raise HTTPException(403, "Log path is outside the allowed log directories")
    if not p.is_file():
        raise HTTPException(404, "Log not found")

    lines = p.read_text(errors="ignore").splitlines()
    return {"path": str(p), "lines": lines[-tail:], "size": p.stat().st_size}


@app.get("/api/runs/checkpoints")
def api_checkpoints(path: str = "", tail: int = 0):
    """True per-well status, read from the pipeline's own checkpoint files.

    A subprocess exit code cannot distinguish "every well failed" from "one well
    hit an OOM and the rest are fine". The checkpoints can.
    """
    watcher = get_watcher()
    # The scratch root is searched too. While a run is staged on local disk its
    # checkpoints are written there, not to the output directory, so leaving it
    # out would blank the per-well view for exactly the run you are watching.
    roots = [Path(p) for p in (watcher.cfg.output_dir,
                               watcher.cfg.driver_options.get("checkpoint_dir"),
                               str(watcher._scratch_root())
                               if watcher.cfg.stage_locally else None) if p]
    if not roots:
        return {"summary": {"wells": 0}, "wells": [], "note": "No output directory configured"}

    folder = Path(path.split("::")[0]) if path else None
    if folder is not None:
        # The pipeline writes a date folder's wells to <output>/<project>/<date>
        # (and a staged run to <scratch>/<project>/<date>). Searching only
        # there turns a whole-disk walk — ~55 s with two projects on a busy
        # disk — into a read of one folder. Falls back to every root when
        # the layout is different.
        project, date = folder.parent.name, folder.name
        narrowed = []
        for r in roots:
            for cand in (r / project / date, r / project / date / project / date):
                if cand.is_dir():
                    narrowed.append(cand)
        if narrowed:
            roots = narrowed
    rows = read_checkpoints(roots, folder)
    return {"summary": summarise(rows), "wells": rows,
            "searched": [str(r) for r in roots]}


# --------------------------------------------------------------------------- #
# Queue
# --------------------------------------------------------------------------- #
LAST_HANDOFF: dict = {"state": "idle"}
HANDOFF_LOCK = threading.Lock()
# One package at a time: each runs the report builder, which takes a minute
# or so per date and reads every result file of those dates.
HANDOFF_BUILD = threading.Lock()
REPORT_SCRIPT = HERE / "report" / "make_report.py"


def _report_projects(folders: Optional[list[str]]) -> dict[Path, Optional[list[str]]]:
    """Project results folder -> dates to report (None: every finished date)."""
    cfg = get_watcher().cfg
    out = cfg.output_dir
    if not out or not Path(out).is_dir():
        raise ValueError("There is no results folder yet. Set 'Results go to' in Settings "
                         "and analyse something first.")
    plan: dict[Path, Optional[list[str]]] = {}
    if folders:
        for f in folders:
            plan.setdefault(cfg.project_dir(f), []).append(Path(f).name)
        plan = {p: sorted(set(d)) for p, d in plan.items() if p and p.is_dir()}
    else:
        plan = {p: None for p in sorted(Path(out).iterdir()) if make_report_is_project(p)}
    if not plan:
        raise ValueError("There are no results to report yet.")
    return plan


def make_report_is_project(path: Path) -> bool:
    """Same test as the report command (report/make_report.py: is_project_dir)."""
    import re
    date = re.compile(r"^\d{6}$")
    if not path.is_dir() or path.name in ("report_tools", "_report_tools", "ActivityScan"):
        return False
    try:
        if any(date.match(x.name) for x in path.iterdir() if x.is_dir()):
            return True
        act = path / "ActivityScan"
        return act.is_dir() and any(date.match(x.name) for x in act.iterdir() if x.is_dir())
    except OSError:
        return False


def _build_package(pdir: Path, dates: Optional[list[str]], requirements: str,
                   label: str = "") -> dict:
    """Run the standard report for one project, then write PROMPT.md into it."""
    import json as _json
    cfg = get_watcher().cfg
    cmd = [cfg.resolve_driver_python(), str(REPORT_SCRIPT), "--project-dir", str(pdir)]
    # Dates named by a finished batch are reported as they are, even if one of
    # their analyses failed; "everything" leaves out dates still in progress.
    cmd += ["--dates", *dates, "--allow-unfinished"] if dates else ["--all"]
    if label:
        cmd += ["--label", label]
    if requirements.strip():
        req = WORK_DIR / "report_requirements.txt"
        req.write_text(requirements)
        cmd += ["--requirements", f"@{req}"]
    rc, out, err = lifecycle.run(cmd, env=dict(os.environ), timeout=6 * 3600)
    i = out.rfind("\n{")
    blob = out[i + 1:] if i >= 0 else (out if out.startswith("{") else "")
    try:
        res = _json.loads(blob)
    except ValueError:
        tail = (err or out).strip().splitlines()[-3:]
        raise RuntimeError(f"{pdir.name}: the report could not be made — " + " / ".join(tail))
    failed = [d for d, ok in (res.get("built") or {}).items() if not ok]
    if failed:
        why = [ln for ln in out.splitlines() if ln.startswith("FAILED ")][:3]
        raise RuntimeError(f"{pdir.name}: the report for {', '.join(failed)} could not be built"
                           + (f" — {' / '.join(why)}" if why else ""))
    folder = Path(res["folder"])
    input_dir = ""
    try:
        man = _json.loads((folder / "MANIFEST.json").read_text())
        input_dir = man.get("input_dir_read_only") or ""
    except (OSError, ValueError):
        pass
    prompt = handoff.write_prompt(
        folder, project=pdir.name, dates=res["dates"], network_wells=res["network_wells"],
        activity_runs=res["activity_runs"], built=res["built"], results_dir=str(pdir),
        input_dir=input_dir or cfg.watch_path_for_project(pdir.name))
    return {"project": pdir.name, "dates": res["dates"], "dir": str(folder),
            "prompt": str(prompt), "report": res["report"], "report_dir": str(folder / "report"),
            "built": res["built"], "network_wells": res["network_wells"],
            "activity_runs": res["activity_runs"],
            "instruction": f"cd {folder} && claude \"Read PROMPT.md and do what it says.\""}


def _make_handoff(folders: Optional[list[str]] = None, label: str = "",
                  requirements: Optional[str] = None, skip: Optional[set[str]] = None,
                  on_project: Optional[Callable[[str], None]] = None) -> dict:
    """Build the standard report and a Claude package for these input folders
    (every finished date of every project, if None). One package per project.
    Projects named in `skip` were made already; `on_project` hears of each one made."""
    cfg = get_watcher().cfg
    plan = _report_projects(folders)
    plan = {p: d for p, d in plan.items() if p.name not in (skip or ())}
    if not plan:          # all made before a restart; only the record was left
        return {"packages": [], "errors": [], "network_wells": 0, "activity_runs": 0}
    req = cfg.ai_requirements if requirements is None else requirements
    with HANDOFF_BUILD:
        with HANDOFF_LOCK:
            LAST_HANDOFF.clear()
            LAST_HANDOFF.update({"state": "running", "started": time.time(), "label": label,
                                 "projects": [p.name for p in plan]})
        packages, errors = [], []
        for pdir, dates in plan.items():
            try:
                packages.append(_build_package(pdir, dates, req, label))
                LOG.info("Report ready for %s: %s", pdir.name, packages[-1]["report"])
                if on_project:
                    on_project(pdir.name)
                _first_look_after_export(pdir.name)
            except lifecycle.ShutdownCut:
                raise
            except Exception as exc:  # noqa: BLE001
                LOG.error("Report for %s failed: %s", pdir.name, exc)
                errors.append(str(exc))
        res = {**(packages[0] if packages else {}), "packages": packages, "errors": errors,
               "network_wells": sum(p["network_wells"] for p in packages),
               "activity_runs": sum(p["activity_runs"] for p in packages)}
        with HANDOFF_LOCK:
            LAST_HANDOFF.update({"state": "done" if packages else "error",
                                 "error": "; ".join(errors) or None, **res,
                                 "finished": time.time()})
    if not packages:
        raise RuntimeError("; ".join(errors) or "Nothing was built.")
    return res


_pending_lock = threading.Lock()


def _pending_path() -> Path:
    return WORK_DIR / "pending_reports.json"


def _pending_read() -> dict[str, dict]:
    """Reports asked for and not made yet: id -> {"folders": [...] or None (every
    date), "label": "...", "done": [projects already made]}."""
    try:
        data = json.loads(_pending_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    ok = {}
    for k, v in data.items():
        if not isinstance(v, dict):
            continue
        folders = v.get("folders")
        if folders is not None and not (isinstance(folders, list) and folders
                                        and all(isinstance(f, str) for f in folders)):
            continue
        done = v.get("done")
        ok[k] = {"folders": folders, "label": str(v.get("label") or ""),
                 "done": [d for d in done if isinstance(d, str)] if isinstance(done, list) else []}
    return ok


def _pending_edit(change: Callable[[dict], None]) -> None:
    """Best effort: a list that cannot be written (a full disk) must not stop the
    report itself; only a restart then could lose it, as before the list."""
    with _pending_lock:
        try:
            data = _pending_read()
            change(data)
            tmp = _pending_path().with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2))
            tmp.replace(_pending_path())
        except OSError as exc:
            LOG.warning("Could not update %s: %s", _pending_path(), exc)


def _report_folders(folders: Optional[list[str]], what: str, label: str = "",
                    rid: Optional[str] = None) -> None:
    """Make the standard report for these folders. Kept in pending_reports.json
    until it is made, or fails on its own, with each project noted as it is
    made: a restart cannot lose it, and the next start makes only what is
    left (_resume_pending_reports)."""
    if rid is None:
        rid = uuid.uuid4().hex
        _pending_edit(lambda d: d.__setitem__(rid, {"folders": folders, "label": label, "done": []}))

    def made(project: str) -> None:
        _pending_edit(lambda d: d[rid]["done"].append(project) if rid in d else None)

    try:
        skip = set(_pending_read().get(rid, {}).get("done", []))
        res = _make_handoff(folders, label=label, skip=skip, on_project=made)
        if res.get("packages"):
            LOG.info("%s: report and Claude package ready — %s", what, res.get("prompt"))
    except lifecycle.ShutdownCut:
        LOG.warning("%s: report left for the next start", what)
        return
    except Exception:  # noqa: BLE001
        LOG.exception("%s: could not make the report", what)
    _pending_edit(lambda d: d.pop(rid, None))


def _resume_pending_reports() -> None:
    seen = set()
    for rid, e in _pending_read().items():
        same = (tuple(e["folders"] or ()), e["label"])
        if same in seen:          # asked for twice: made once
            _pending_edit(lambda d: d.pop(rid, None))
            continue
        seen.add(same)
        names = ", ".join(Path(f).name for f in e["folders"]) if e["folders"] else "every date"
        _report_folders(e["folders"], f"{names} (carried on after a restart)", e["label"], rid)


def _batch_handoff(batch: dict) -> None:
    """Report a finished batch. Runs on its own thread. The standard report
    reads the Bench's own results, so Nextflow, axonal tracking and chosen
    sorter runs are not part of it."""
    folders = sorted({k.split("::")[0] for k in batch.get("keys", [])
                      if not k.endswith(tuple(f"::{j}" for j in (JOB_NEXTFLOW, JOB_AXON, *SORTERS)))})
    if folders:
        _report_folders(folders, f"Batch {batch['id']}")


def _date_handoff(folder: str) -> None:
    """Report a date the watcher analysed on its own (not part of a batch)."""
    if not get_watcher().cfg.auto_handoff:
        return
    _report_folders([folder], Path(folder).name)


def _recipe_for(payload: QueuePayload) -> Optional[dict]:
    """The saved recipe a custom-pipeline request names; None for the other lanes."""
    if payload.lane not in LANES:
        raise HTTPException(400, "Choose MEA Orchestration, Nextflow, both pipelines, a custom pipeline, "
                                 "axonal tracking or a spike sorter.")
    if payload.lane != "custom":
        return None
    if payload.keep_recipe and len(payload.folders) == 1:
        w = get_watcher()
        ran = w.state.get(w.state_key(Path(payload.folders[0]).resolve(), JOB_CUSTOM)).get("recipe")
        if ran and ran.get("id") == payload.recipe_id:
            return ran
    recipe = get_recipes().get(payload.recipe_id or "")
    if recipe is None:
        raise HTTPException(400, "Choose a saved custom pipeline (Pipelines page).")
    return recipe


@app.post("/api/queue/inspect")
def api_queue_inspect(payload: QueuePayload):
    """What queueing these folders would do, before anything is started."""
    recipe = _recipe_for(payload)
    return {"folders": get_watcher().inspect_folders(payload.folders, lane=payload.lane, recipe=recipe)}


@app.post("/api/queue")
def api_queue(payload: QueuePayload, request: Request):
    if not payload.folders:
        raise HTTPException(400, "Select at least one folder.")
    watcher = get_watcher()
    errors = watcher.cfg.validate()
    if errors:
        raise HTTPException(400, {"errors": errors})

    recipe = _recipe_for(payload)
    if JOB_NEXTFLOW in LANES[payload.lane]:
        problems = watcher.cfg.nextflow_problems()
        if problems:
            raise HTTPException(400, {"errors": problems})
    if JOB_AXON in LANES[payload.lane]:
        problems = watcher.cfg.axon_problems()
        if problems:
            raise HTTPException(400, {"errors": problems})
    sorters = tuple(j for j in LANES[payload.lane] if j in SORTERS)
    if sorters:
        problems = watcher.cfg.sorting_problems(sorters)
        if problems:
            raise HTTPException(400, {"errors": problems})
    if recipe is not None:
        problems = watcher.cfg.custom_problems(recipe)
        if problems:
            raise HTTPException(400, {"errors": problems})

    auto = watcher.cfg.auto_handoff if payload.auto_handoff is None else payload.auto_handoff
    res = watcher.queue_folders(
        payload.folders, rerun=payload.rerun,
        on_complete=_batch_handoff if auto else None, user=_user(request),
        priority=payload.priority, redo=payload.redo, lane=payload.lane, recipe=recipe)
    if res["queued"]:
        _audit(request, "queued for analysis" + (" again" if payload.rerun else "")
               + {"standard": "", "nextflow": " with Nextflow", "both": " and with Nextflow",
                  "axon": " for axonal tracking", "kilosort": " for spike sorting with Kilosort",
                  "lupin": " for spike sorting with Lupin",
                  "sorters": " for spike sorting with Kilosort and Lupin",
                  "custom": f" with the custom pipeline “{(recipe or {}).get('name')}”"}[payload.lane]
               + (", every well from the beginning" if payload.redo else "")
               + (" as priority" if payload.priority else ""),
               _dates(q["path"] for q in res["queued"]))
    if not res["queued"]:
        # Nothing to do is a useful answer, not an error — but say why.
        reasons = sorted({(Path(s["path"]).name + (f" ({JOB_LABELS.get(s['job'], s['job'])})"
                                                   if s.get("job") else "") + ": " + s.get("reason", ""))
                          for s in res["skipped"]})
        raise HTTPException(409, "Nothing was queued.\n" + "\n".join(reasons))
    return res


# --------------------------------------------------------------------------- #
# Routes — axonal tracking (axon_lane.py)
# --------------------------------------------------------------------------- #
_well_results: dict[str, tuple[tuple, dict]] = {}     # well folder -> (when its files were written, its numbers)


def _written(folder: Path, *names: str) -> tuple:
    """When each file was written, 0 for one that is not there (yet)."""
    def at(f: Path) -> int:
        try:
            return f.stat().st_mtime_ns
        except OSError:
            return 0
    return tuple(at(folder / n) for n in names)


def _well_result(lane, folder: Path) -> Optional[dict]:
    """The lane's well_result, read again only when the well was analysed again.
    A well's files arrive one by one: what is not there yet is looked for again
    the next time."""
    when = _written(folder, "done.json", "summary.json", "skipped.json")
    if not when[0]:
        return None
    hit = _well_results.get(str(folder))
    if hit is None or hit[0] != when:
        result = lane.well_result(folder)
        if result is None:
            return None
        hit = _well_results[str(folder)] = (when, result)
    return hit[1]


@app.get("/api/axons")
def api_axons():
    """Every date given to axonal tracking, newest recording first, with its wells.

    From the state file and the wells' small result files: the recordings are
    not read."""
    w = get_watcher()
    cfg = w.cfg
    dates = []
    for key, e in w.state.all().items():
        if not key.endswith(f"::{JOB_AXON}"):
            continue
        folder = Path(key.split("::")[0])
        out = Path(e.get("output_dir") or cfg.result_dir_for(folder, JOB_AXON))
        wells = []
        for unit, u in (e.get("nf_units") or {}).items():
            rel = Path(u.get("rel") or "")
            wells.append({"unit": unit, "chip": rel.parts[0] if len(rel.parts) > 1 else "",
                          "run": rel.parent.name, "well": u.get("well"), "status": u.get("status"),
                          "step": u.get("step"), "node": u.get("node"), "error": u.get("error"),
                          "result": _well_result(axon_lane, out / unit)})
        dates.append({"path": key, "folder": str(folder), "date": folder.name, "project": cfg.project_of(folder),
                      "status": e.get("status"), "detail": e.get("error") or e.get("detail"),
                      "started_by": e.get("started_by"),
                      "wells": sorted(wells, key=lambda x: (x["chip"], x["run"], x["well"] or ""))})
    dates.sort(key=lambda d: (d["date"], d["project"]), reverse=True)
    return {"enabled": cfg.axon_enabled, "output_dir": cfg.axon_output_dir, "dates": dates,
            "problems": cfg.axon_problems() if cfg.axon_enabled else []}


def _take_off_list(key: str, name: str, request: Request) -> None:
    """Take a date off a lane's list ("the <name> list"). A waiting one leaves
    the line first; a running one must be put on hold. Results are not touched."""
    w = get_watcher()
    status = w.state.get(key).get("status")
    if status is None:
        raise HTTPException(404, f"This date is not on the {name} list.")
    if status == "running":
        raise HTTPException(409, "This date is being analysed. Put it on hold on the Progress page first.")
    if status in w.IN_FLIGHT:
        w.hold([key])
        until = time.time() + 15
        while w.state.get(key).get("status") in w.IN_FLIGHT:
            if time.time() > until:
                raise HTTPException(409, "It is leaving the line. Try again in a minute.")
            time.sleep(0.2)
    w.state.reset(key)
    if w.history is not None:
        w.history.close_open(key, f"removed from the {name} list")
    _audit(request, f"removed from the {name} list", _dates([key]))


@app.post("/api/axons/remove")
def api_axons_remove(payload: RunKeyPayload, request: Request):
    if not payload.path.endswith(f"::{JOB_AXON}"):
        raise HTTPException(404, "This date is not on the axonal tracking list.")
    _take_off_list(payload.path, "axonal tracking", request)
    return {"ok": True}


def _axon_well(project: str, date: str, unit: str) -> Path:
    """One well's results folder; 404 when there is none."""
    root = Path(get_watcher().cfg.axon_output_dir or "/nonexistent")
    if not all(first_look.valid_project(x) for x in (project, date, unit)):
        raise HTTPException(404, "Results not found")
    folder = root / project / date / unit
    if not (folder / "done.json").is_file():
        raise HTTPException(404, "Results not found")
    return folder.resolve()


@app.get("/api/axons/results/{project}/{date}/{unit}")
def api_axons_results(project: str, date: str, unit: str):
    """One well's numbers and its neurons."""
    folder = _axon_well(project, date, unit)
    result = axon_lane.well_result(folder)
    if result is None:
        raise HTTPException(404, "Results not found")
    try:
        rows = [] if "skipped" in result else axon_lane.neurons(folder)
    except (OSError, KeyError, ValueError):
        raise HTTPException(500, "The table of this well's neurons could not be read.")
    return {"result": result, "neurons": rows, "folder": str(folder),
            "picture": (folder / "all_axons.png").is_file()}


@app.get("/api/axons/file/{project}/{date}/{unit}/{rel:path}")
def api_axons_file(project: str, date: str, unit: str, rel: str):
    """A picture or the table of one well, only from under its results folder."""
    base = _axon_well(project, date, unit)
    try:
        p = (base / rel).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(404, "File not found")
    if not p.is_relative_to(base) or not p.is_file():
        raise HTTPException(403, "Not a file of this well's results")
    return FileResponse(p, filename=f"{unit}-{p.name}" if p.suffix == ".csv" else None)


# --------------------------------------------------------------------------- #
# Routes — spike sorting with a chosen sorter (sorter_lane.py)
# --------------------------------------------------------------------------- #
_same_neurons: dict[tuple, Optional[int]] = {}      # both wells' folders and file times -> neurons in common


@app.get("/api/sorting")
def api_sorting():
    """Every date sorted with a chosen sorter, newest recording first: its
    wells, each with what every sorter it was given to made of it.

    From the state file and the wells' small result files: the recordings are
    not read."""
    w = get_watcher()
    cfg = w.cfg
    dates: dict[str, dict] = {}
    for key, e in w.state.all().items():
        name, _, job = key.rpartition("::")
        if job not in SORTERS:
            continue
        folder = Path(name)
        d = dates.setdefault(name, {"folder": name, "date": folder.name, "project": cfg.project_of(folder),
                                    "runs": {}, "wells": {}})
        d["runs"][job] = {"path": key, "status": e.get("status"), "detail": e.get("error") or e.get("detail"),
                          "started_by": e.get("started_by")}
        out = Path(e.get("output_dir") or cfg.result_dir_for(folder, job))
        for unit, u in (e.get("nf_units") or {}).items():
            rel = Path(u.get("rel") or "")
            well = d["wells"].setdefault(unit, {
                "unit": unit, "chip": rel.parts[0] if len(rel.parts) > 1 else "", "run": rel.parent.name,
                "well": u.get("well"), "sorters": {}})
            well["sorters"][job] = {
                "status": u.get("status"), "step": u.get("step"), "node": u.get("node"), "error": u.get("error"),
                "result": _well_result(sorter_lane, out / sorter_lane.well_folder(str(rel), u.get("well")))}
    listed = [{**d, "wells": sorted(d["wells"].values(), key=lambda x: (x["chip"], x["run"], x["well"] or ""))}
              for d in dates.values()]
    listed.sort(key=lambda d: (d["date"], d["project"]), reverse=True)
    return {"enabled": cfg.sorting_enabled, "output_dir": cfg.sorting_output_dir, "dates": listed,
            "problems": cfg.sorting_problems() if cfg.sorting_enabled else []}


@app.post("/api/sorting/remove")
def api_sorting_remove(payload: RunKeyPayload, request: Request):
    if not payload.path.endswith(tuple(f"::{j}" for j in SORTERS)):
        raise HTTPException(404, "This date is not on the spike sorting list.")
    _take_off_list(payload.path, "spike sorting", request)
    return {"ok": True}


def _sorted_well(sorter: str, project: str, date: str, unit: str) -> Path:
    """One well's results folder from one sorter; 404 when there is none."""
    w = get_watcher()
    if sorter in SORTERS:
        for key, e in w.state.all().items():
            u = (e.get("nf_units") or {}).get(unit)
            if not u or not key.endswith(f"::{sorter}"):
                continue
            run_dir = Path(key.rpartition("::")[0])
            if (w.cfg.project_of(run_dir), run_dir.name) != (project, date):
                continue
            out = Path(e.get("output_dir") or w.cfg.result_dir_for(run_dir, sorter)).resolve()
            folder = (out / sorter_lane.well_folder(u.get("rel") or "", u.get("well"))).resolve()
            if folder.is_relative_to(out) and (folder / "done.json").is_file():
                return folder
    raise HTTPException(404, "Results not found")


SORTED_PICTURES = {"raster": "raster_burst_plot_60s.png"}


@app.get("/api/sorting/results/{project}/{date}/{unit}")
def api_sorting_results(project: str, date: str, unit: str):
    """One well as each sorter saw it, and how many neurons the two agree on."""
    found: dict[str, Path] = {}
    for sorter in SORTERS:
        try:
            found[sorter] = _sorted_well(sorter, project, date, unit)
        except HTTPException:
            continue
    if not found:
        raise HTTPException(404, "Results not found")
    same = None
    if len(found) == len(SORTERS):
        a, b = (found[s] for s in SORTERS)
        key = tuple((str(f), *_written(f, "done.json", "spikes.npz")) for f in (a, b))
        same = _same_neurons.get(key)
        if same is None:
            same = sorter_lane.same_neurons(a, b)
            if same is not None:
                _same_neurons[key] = same
    return {"same": same, "sorters": {s: {
        "result": _well_result(sorter_lane, f), "folder": str(f),
        "pictures": {k: name for k, name in SORTED_PICTURES.items() if (f / name).is_file()},
        "files": [n for n in ("metrics_curated.xlsx", "rejection_log.xlsx", "waveforms_grid.pdf")
                  if (f / n).is_file()]} for s, f in found.items()}}


@app.get("/api/sorting/file/{sorter}/{project}/{date}/{unit}/{rel:path}")
def api_sorting_file(sorter: str, project: str, date: str, unit: str, rel: str):
    """A picture or a table of one sorted well, only from under its results folder."""
    base = _sorted_well(sorter, project, date, unit)
    try:
        p = (base / rel).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(404, "File not found")
    if not p.is_relative_to(base) or not p.is_file():
        raise HTTPException(403, "Not a file of this well's results")
    return FileResponse(p, filename=f"{unit}-{sorter_lane.LABEL[sorter]}-{p.name}" if p.suffix == ".xlsx" else None)


# --------------------------------------------------------------------------- #
# Routes — custom pipelines (recipes.py)
# --------------------------------------------------------------------------- #
class RecipePayload(BaseModel):
    name: str = ""
    steps: dict[str, str] = {}
    settings: dict[str, dict] = {}


class RecipeCheckPayload(BaseModel):
    steps: dict[str, str] = {}


@app.get("/api/recipes")
def api_recipes():
    """The lab's saved custom pipelines, and the steps to build one from."""
    ready = get_watcher().cfg.nextflow_import_ready
    return {"recipes": get_recipes().list(), "steps": recipes.choices(recipes.DEFAULT_STEPS, ready),
            "default_steps": recipes.DEFAULT_STEPS, "import_ready": ready}


@app.post("/api/recipes/check")
def api_recipes_check(payload: RecipeCheckPayload):
    """For the builder: which choices each step allows after the ones before it."""
    ready = get_watcher().cfg.nextflow_import_ready
    steps = {k: payload.steps.get(k) or "" for k in recipes.STEP_KEYS}
    return {"steps": recipes.choices(steps, ready), "problems": recipes.problems(steps, ready),
            "summary": recipes.summary(steps),
            "plan": recipes.plan({"steps": steps, "settings": {}}) if not recipes.problems(steps, ready) else None}


def _save_recipe(payload: RecipePayload, request: Request, recipe_id: Optional[str] = None) -> dict:
    user = _user(request) or {}
    try:
        saved = get_recipes().save(name=payload.name, steps=payload.steps, settings=payload.settings,
                                   by=user.get("name"), recipe_id=recipe_id,
                                   import_ready=get_watcher().cfg.nextflow_import_ready)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    _audit(request, "changed the custom pipeline" if recipe_id else "saved a custom pipeline",
           f"{saved['name']} ({saved['summary']})")
    return {"recipe": saved}


@app.post("/api/recipes")
def api_recipes_add(payload: RecipePayload, request: Request):
    return _save_recipe(payload, request)


@app.put("/api/recipes/{recipe_id}")
def api_recipes_change(recipe_id: str, payload: RecipePayload, request: Request):
    """Change a saved pipeline. Dates already queued with it keep the steps
    they were queued with; its earlier results stay in their own folder."""
    return _save_recipe(payload, request, recipe_id)


@app.delete("/api/recipes/{recipe_id}")
def api_recipes_delete(recipe_id: str, request: Request):
    """Forget a saved pipeline. Its results are not touched."""
    store = get_recipes()
    recipe = store.get(recipe_id)
    if recipe is None or not store.delete(recipe_id):
        raise HTTPException(404, "That pipeline no longer exists.")
    _audit(request, "removed the custom pipeline", recipe["name"])
    return {"ok": True}


@app.get("/api/queue")
def api_queue_status():
    with HANDOFF_LOCK:
        last = dict(LAST_HANDOFF)
    return {"batches": get_watcher().batches(), "handoff": last}


@app.get("/api/logs")
def api_logs(since: int = 0, limit: int = 500):
    """Live watcher activity — polled by the UI with the last seq it received."""
    return {"lines": LOG_RING.since(since, limit), "last_seq": LOG_RING.seq}


# --------------------------------------------------------------------------- #
# AI report handoff
# --------------------------------------------------------------------------- #
class RequirementsPayload(BaseModel):
    text: str = ""
    auto_handoff: Optional[bool] = None


class HandoffPayload(BaseModel):
    folders: list[str] = []      # input folders to cover; empty = everything
    label: str = ""


@app.post("/api/requirements")
def api_requirements(payload: RequirementsPayload, request: Request):
    """Save the report requirements. Allowed while running — it is not a
    pipeline setting, and the text box should never be locked."""
    watcher = get_watcher()
    watcher.cfg.ai_requirements = payload.text
    if payload.auto_handoff is not None:
        watcher.cfg.auto_handoff = payload.auto_handoff
    watcher.cfg.save(CONFIG_PATH)
    _audit(request, "saved the AI report instructions",
           "" if payload.auto_handoff is None else
           f"automatic reports {'on' if payload.auto_handoff else 'off'}")
    return {"ok": True, "chars": len(payload.text)}


@app.post("/api/handoff")
def api_handoff(payload: HandoffPayload, request: Request):
    """Start building reports and Claude packages; poll GET /api/handoff.

    In the background: a report takes a minute or so per date, and "every
    date" can be many minutes."""
    label = "".join(ch for ch in payload.label if ch.isalnum() or ch in "-_")[:40]
    folders = payload.folders or None
    try:
        _report_projects(folders)                 # fail now if there is nothing to do
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if HANDOFF_BUILD.locked():
        raise HTTPException(409, "A report is already being made. Wait for it to finish.")

    def run():
        # Failures are recorded in LAST_HANDOFF; a restart carries it on.
        _report_folders(folders, "Report asked for on the page", label=label)
    with HANDOFF_LOCK:
        LAST_HANDOFF.clear()
        LAST_HANDOFF.update({"state": "running", "started": time.time(), "label": label})
    threading.Thread(target=run, name="mea-report", daemon=True).start()
    _audit(request, "asked for a report", _dates(folders) if folders else "every finished date")
    return {"state": "running"}


# --------------------------------------------------------------------------- #
# Finished reports (read-only)
# --------------------------------------------------------------------------- #
def _report_files() -> list[Path]:
    """report.html files written into handoff folders under the output dir:
    each handoff's own, and each date's inside a report of several dates."""
    out = get_watcher().cfg.output_dir
    if not out or not Path(out).is_dir():
        return []
    return sorted(Path(out).glob("*/AI_HANDOFF/*/report/report.html")) + \
        sorted(Path(out).glob("*/AI_HANDOFF/*/report/dates/*/report.html")) + \
        sorted(Path(out).glob("AI_HANDOFF/*/report/report.html"))


@app.get("/api/reports")
def api_reports():
    """The newest report for each recording folder, keyed project/date.

    Handoff folders are named <stamp>_<label>; the label is the date for
    per-date handoffs. Older handoffs for the same date are superseded.
    """
    latest: dict[str, dict] = {}
    for f in _report_files():
        if f.parent.parent.name == "dates":
            # One date of a report of several: .../<handoff>/report/dates/<date>/report.html.
            # It counts for that date, so the date has its own report to open.
            hdir, date_label = f.parents[3], f.parent.name
        else:
            hdir, date_label = f.parent.parent, None
        stamp, _, label = hdir.name.partition("_")
        stamp2, _, label2 = label.partition("_")
        if stamp2.isdigit():                      # <date>_<time>_<label>
            stamp, label = f"{stamp}_{stamp2}", label2
        project = hdir.parent.parent.name if hdir.parent.parent != Path(get_watcher().cfg.output_dir) else ""
        label = date_label or label
        key = f"{project}/{label}"
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        if key not in latest or mtime > latest[key]["mtime"]:
            latest[key] = {"project": project, "label": label, "path": str(f),
                           "built": datetime.fromtimestamp(mtime).isoformat(timespec="minutes"),
                           "mtime": mtime}
    return {"reports": sorted(latest.values(), key=lambda r: (r["project"], r["label"]))}


@app.get("/api/reports/view")
def api_report_view(path: str):
    """Serve one report.html — only files that _report_files() lists."""
    allowed = {str(f.resolve()) for f in _report_files()}
    try:
        p = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "Report not found")
    if str(p) not in allowed:
        raise HTTPException(403, "Not a report written by this tool")
    return FileResponse(p, media_type="text/html")


@app.get("/api/maxwell/view")
def api_maxwell_view(path: str):
    """Serve one maxwell_summary.html, only from under the results folders."""
    cfg = get_watcher().cfg
    roots = [Path(r).resolve() for r in (cfg.output_dir, cfg.activity_out) if r]
    try:
        p = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "Page not found")
    if p.name != MAXWELL_PAGE or not any(p.is_relative_to(r) for r in roots):
        raise HTTPException(403, "Not a MaxWell page of this bench's results")
    return FileResponse(p, media_type="text/html")


@app.get("/api/handoff")
def api_handoff_status():
    with HANDOFF_LOCK:
        return dict(LAST_HANDOFF)


# --------------------------------------------------------------------------- #
# First-look report (BenShalomLab/MEA_Bench_Reports), see first_look.py
# --------------------------------------------------------------------------- #
_first_look: Optional[first_look.FirstLook] = None
_first_look_lock = threading.Lock()


def get_first_look() -> first_look.FirstLook:
    global _first_look
    with _first_look_lock:
        if _first_look is None:
            _first_look = first_look.FirstLook(WORK_DIR / "first_look", lambda: get_watcher().cfg,
                                               _analysed_dates)
        return _first_look


def _analysed_dates(project: str) -> dict[str, str]:
    """{date: input folder} for the project's finished dates, from the run history, the
    watcher and the Master Sheet; where a date was analysed from two folders, the newest."""
    newest: dict[str, tuple[str, str]] = {}

    def seen(folder: Optional[str], when: Optional[str]) -> None:
        f = Path(folder or "")
        if (folder and re.fullmatch(r"\d{6}", f.name) and JobConfig.project_of(f) == project and f.is_dir()
                and (f.name not in newest or (when or "") > newest[f.name][0])):
            newest[f.name] = (when or "", str(f))

    w = get_watcher()
    sources = (
        lambda: [(r["folder"], r["completed_at"]) for r in
                 w.history.list(project=project, status="done", limit=100000)["runs"]] if w.history else [],
        lambda: [(k.split("::")[0], e.get("completed_at")) for k, e in w.state.all().items()
                 if e.get("status") == "done"],
        lambda: [(r["path"], r.get("finished") or r.get("updated")) for r in
                 get_feeder().db.list(state="done", q=project, limit=1000)["dates"]],
    )
    for source in sources:
        try:
            for folder, when in source():
                seen(folder, when)
        except Exception:  # noqa: BLE001 — one record unreadable: use the others
            LOG.exception("%s: could not read where its dates were analysed from", project)
    return {date: folder for date, (_, folder) in newest.items()}


def _first_look_after_export(project: str) -> None:
    """Queue the project's first-look report once its AI_HANDOFF export is written."""
    if not get_watcher().cfg.first_look:
        return
    try:
        get_first_look().request(project, "after the AI_HANDOFF export")
    except Exception:  # noqa: BLE001 — the export itself has succeeded
        LOG.exception("%s: could not queue the first-look report", project)


def _first_look_page(project: str, report: str) -> str:
    """The URL that opens a finished report, or "" if it is not under REPORTS_ROOT/PROJECT."""
    root = first_look.reports_root(get_watcher().cfg)
    try:
        rel = Path(report).resolve().relative_to((root / project).resolve()) if root else None
    except (OSError, ValueError):
        rel = None
    return f"/api/first-look/view/{project}/{rel.as_posix()}" if rel else ""


@app.get("/api/first-look")
def api_first_look():
    cfg = get_watcher().cfg
    projects = []
    for name, e in sorted(get_first_look().snapshot().items()):
        projects.append({"project": name, **e,
                         "url": _first_look_page(name, e["report"]) if e.get("report") else ""})
    root = first_look.reports_root(cfg)
    return {"enabled": cfg.first_look, "dir": cfg.first_look_dir, "config": cfg.first_look_config,
            "python": cfg.first_look_python, "reports_root": str(root) if root else "",
            "problems": first_look.problems(cfg), "projects": projects}


class FirstLookSettings(BaseModel):
    enabled: bool = False
    dir: str = ""
    config: str = ""
    python: str = ""


@app.post("/api/first-look/settings")
def api_first_look_settings(payload: FirstLookSettings, request: Request):
    """Save where the report is and whether it runs. It is switched on only when
    everything it needs is there. Allowed while analyses run: it is not theirs."""
    watcher = get_watcher()
    cfg = watcher.cfg
    trial = SimpleNamespace(first_look=payload.enabled, first_look_dir=payload.dir.strip(),
                            first_look_config=payload.config.strip(),
                            first_look_python=payload.python.strip())
    errs = first_look.problems(trial) if payload.enabled else []
    if errs:
        raise HTTPException(400, {"errors": errs})
    root = first_look.reports_root(trial)
    if payload.enabled and root and any(r and path_is_within(root, r) for r in
                                        (cfg.output_dir, cfg.activity_out)):
        raise HTTPException(400, {"errors": [f"REPORTS_ROOT {root} is inside the Bench results; "
                                             "the report refuses that, so choose a folder outside."]})
    for k in ("first_look", "first_look_dir", "first_look_config", "first_look_python"):
        setattr(cfg, k, getattr(trial, k))
    cfg.save(CONFIG_PATH)
    if cfg.first_look:
        get_first_look().kick()
    _audit(request, "saved the first-look report settings",
           f"{'on' if cfg.first_look else 'off'}" + (f" — {cfg.first_look_dir}" if cfg.first_look_dir else ""))
    return api_first_look()


class FirstLookRun(BaseModel):
    project: str = ""


@app.post("/api/first-look/run")
def api_first_look_run(payload: FirstLookRun, request: Request):
    """Build one project's report now, from its current exports."""
    cfg = get_watcher().cfg
    if not cfg.first_look:
        raise HTTPException(409, "Switch on first-look reports first (Reports → Making reports).")
    errs = first_look.problems(cfg)
    if errs:
        raise HTTPException(400, {"errors": errs})
    if not first_look.valid_project(payload.project):
        raise HTTPException(400, "Choose a project.")
    if not (cfg.output_dir and (Path(cfg.output_dir) / payload.project).is_dir()):
        raise HTTPException(404, f"{payload.project} has no results in {cfg.output_dir}.")
    result = get_first_look().request(payload.project, "asked for on the Reports page")
    _audit(request, "asked for the first-look report", payload.project)
    return {"ok": True, "result": result}


@app.get("/api/first-look/view/{project}/{rel:path}")
def api_first_look_view(project: str, rel: str):
    """Serve the report's files, only from under REPORTS_ROOT/<project>."""
    root = first_look.reports_root(get_watcher().cfg)
    if root is None or not first_look.valid_project(project):
        raise HTTPException(404, "Report not found")
    base = (root / project).resolve()
    try:
        p = (base / (rel or "report.html")).resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "Report not found")
    if not p.is_relative_to(base) or not p.is_file():
        raise HTTPException(403, "Not a file of this project's first-look report")
    return FileResponse(p)


# --------------------------------------------------------------------------- #
# Signing in
# --------------------------------------------------------------------------- #
class LoginPayload(BaseModel):
    name: str = ""
    email: str = ""


@app.post("/api/login")
def api_login(payload: LoginPayload, request: Request):
    try:
        token, user = get_accounts().login(
            payload.name, payload.email, ip=request.client.host if request.client else "")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    request.state.user = user
    _audit(request, "signed in", request.client.host if request.client else "")
    resp = JSONResponse({"user": user})
    resp.set_cookie(SESSION_COOKIE, token, max_age=30 * 86400, httponly=True, samesite="lax")
    return resp


@app.post("/api/logout")
def api_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    user = get_accounts().user_for(token)
    if user:
        request.state.user = user
        _audit(request, "signed out")
    get_accounts().logout(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@app.get("/api/me")
def api_me(request: Request):
    """Who is signed in on this browser; {"user": null} if nobody."""
    return {"user": get_accounts().user_for(request.cookies.get(SESSION_COOKIE))}


@app.get("/api/audit")
def api_audit(limit: int = 100):
    return {"entries": get_accounts().audit(max(1, min(limit, 1000))),
            "users": get_accounts().users()}


# --------------------------------------------------------------------------- #
# Frontend
# --------------------------------------------------------------------------- #
def _app_version() -> str:
    """The page's version: app.js's mtime, so a rebuilt UI is never served
    from cache and an open page can tell it is older than the server's."""
    app_js = FRONTEND.parent / "app.js"
    try:
        return str(int(app_js.stat().st_mtime))
    except OSError:
        return "0"


@app.get("/")
def index():
    if not FRONTEND.exists():
        return JSONResponse({"error": f"Frontend not found at {FRONTEND}"}, status_code=500)
    return HTMLResponse(FRONTEND.read_text().replace("__APP_VERSION__", _app_version()),
                        headers={"Cache-Control": "no-cache"})


def _resume_after_restart() -> None:
    try:
        get_watcher().resume_interrupted(report=_batch_handoff)
    except Exception:  # noqa: BLE001 — the server runs on; Resume is still there
        LOG.exception("Could not carry on the runs the restart cut short")
    try:
        out = get_watcher().cfg.output_dir
        if out:
            handoff.put_aside_abandoned(Path(out).glob(f"*/{handoff.HANDOFF_DIRNAME}"))
    except Exception:  # noqa: BLE001
        LOG.exception("Could not check for half-made exports")
    try:
        _resume_pending_reports()
    except Exception:  # noqa: BLE001
        LOG.exception("Could not make the reports a restart left")
    try:
        if get_watcher().cfg.first_look:
            get_first_look()   # its saved queue starts building again
    except Exception:  # noqa: BLE001
        LOG.exception("Could not start the first-look queue")


def main() -> None:
    global WORK_DIR, CONFIG_PATH
    p = argparse.ArgumentParser(description="MEA pipeline control UI server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR,
                   help="Where job config, watcher state, and logs are written")
    p.add_argument("--mea-repo", default=None,
                   help="Path to the MEA-Analysis checkout (else $MEA_REPO, else ../MEA-Analysis)")
    p.add_argument("--strict", action="store_true",
                   help="Refuse to start if the MEA repo is missing or its options have drifted")
    a = p.parse_args()
    # The report command asks this server whether a date has finished; the
    # report_tools launcher written into the results folder passes it on.
    os.environ["MEA_STATUS_URL"] = f"http://127.0.0.1:{a.port}/api/status"

    WORK_DIR = a.work_dir
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH = WORK_DIR / "job.json"

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    # Capture watcher + API activity for the UI's live log panel.
    LOG_RING.setLevel(logging.INFO)
    for name in ("mea.watcher", "mea.api"):
        logging.getLogger(name).addHandler(LOG_RING)

    if not FRONTEND.exists():
        raise SystemExit(f"Frontend missing: {FRONTEND}\n"
                         "Expected orchestration/static/index.html next to api.py.")

    # Fail fast with a clear message if the port is taken.
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        probe.bind((a.host, a.port))
    except OSError as exc:
        raise SystemExit(f"Cannot bind {a.host}:{a.port} — {exc}\n"
                         f"Another process may be using it. Try --port {a.port + 1}.")
    finally:
        probe.close()

    url_host = "localhost" if a.host in ("0.0.0.0", "127.0.0.1") else a.host
    repo = find_mea_repo(a.mea_repo)
    if repo:
        os.environ["MEA_REPO"] = str(repo)
    report_repo(repo, strict=a.strict)
    LOG.info("Work dir: %s", WORK_DIR)
    LOG.info("=" * 58)
    LOG.info("  Open this in your browser:  http://%s:%s", url_host, a.port)
    LOG.info("  (do not open index.html directly — it must be served)")
    LOG.info("=" * 58)

    # Old projects: the loop starts now and does nothing until they are
    # turned on in Settings.
    get_feeder().start()
    # People's runs a restart cut short carry on by themselves, as Resume
    # would (cluster jobs are followed again by the watcher itself).
    threading.Thread(target=_resume_after_restart, name="mea-resume", daemon=True).start()

    import asyncio
    import uvicorn

    class BenchServer(uvicorn.Server):
        # The shutdown is known the moment the signal arrives, before any child
        # can be seen to end: a job ended by it is then carried on, not failed.
        def handle_exit(self, sig, frame):
            lifecycle.begin_shutdown(f"signal {sig}")
            super().handle_exit(sig, frame)

        async def shutdown(self, sockets=None):
            # The jobs end themselves once they see the shutdown (within seconds);
            # waited for alongside the open requests, well inside systemd's 60 s.
            children = asyncio.create_task(asyncio.to_thread(lifecycle.wait_for_children, 40))
            await super().shutdown(sockets)
            left = await children
            if left:
                LOG.warning("Stopping with child processes still running: %s", left)

    # A page left open holds a request; without a limit the bench waited on it
    # until systemd killed everything a minute later, still starting new jobs.
    BenchServer(uvicorn.Config(app, host=a.host, port=a.port, log_level="warning",
                               timeout_graceful_shutdown=5)).run()


if __name__ == "__main__":
    main()
