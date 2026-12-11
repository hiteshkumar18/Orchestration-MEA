"""
First-look report: the lab's report for a whole project, built after each AI_HANDOFF export.

The report lives in BenShalomLab/MEA_Bench_Reports. The bench only starts it, on
this machine, one project at a time:

    cd <first_look_dir>
    REPORT_PYTHON=<first_look_python> MPLCONFIGDIR=... \
        bash run.sh all PROJECT --config <first_look_config>

Exit 0: built, and the last line on stdout is the path to report.html. Exit 2: a
configuration or input problem, with the reason on stderr. A rerun rebuilds the
report from the current exports, so a project asked for again while it is being
built is built once more when it finishes.

The report finds a project's raw data (its MaxLab run tags) under RAW_DATA_ROOT as
<root>/<disk>/<project>/<project>. Projects stored elsewhere, on two disks, or analysed
from more than one folder do not fit that, so the bench gives each build its own root:
<work>/first_look/raw/<project>/<project>/<project>/<date>, one link per finished date
to the folder the bench analysed (the newest analysis of that date). The report reads
through the links; nothing under them is ever written.

What the bench knows about each project is kept in <work>/first_look/state.json.
A request that was waiting or being built when the bench stopped is asked for
again when it starts, since a rerun is safe. A build the bench ends because it is
shutting down is left "running" for exactly that, never recorded as failed.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import lifecycle

LOG = logging.getLogger("mea.first_look")

EXIT_INPUT_PROBLEM = 2
TIMEOUT_SECONDS = 2 * 3600
# The report's own location settings. Taken from its configuration file only: the
# bench's environment holds some of them (MEA_REPO), and the report lets the
# environment win, so a stray value would send it somewhere else.
REPORT_SETTINGS = ("BENCH_RESULTS_ROOT", "REPORTS_ROOT", "RUN_TAGS_FILE", "REPORT_DESIGN",
                   "FIGURE_STYLE_REPO", "RASTER_WINDOWS_FILE", "MEA_REPO", "PER_ELECTRODE_ROOT",
                   "BURST_ARCHIVE", "RAW_DATA_ROOT", "MASTER_SHEET")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def config_value(path: str, key: str) -> str:
    """KEY=VALUE from the report's configuration file; "" if it is not set."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        name, sep, value = line.strip().partition("=")
        if sep and name.strip() == key and not name.lstrip().startswith("#"):
            return value.strip().strip("'\"")
    return ""


def reports_root(cfg: Any) -> Optional[Path]:
    """REPORTS_ROOT from the configuration file: where the reports are written.
    As in the report, a relative path is relative to the configuration file."""
    root = config_value(cfg.first_look_config, "REPORTS_ROOT") if cfg.first_look_config else ""
    if not root:
        return None
    path = Path(root).expanduser()
    return path if path.is_absolute() else Path(cfg.first_look_config).resolve().parent / path


def problems(cfg: Any) -> list[str]:
    """What building the report on this machine still needs."""
    errs = []
    folder = Path(cfg.first_look_dir) if cfg.first_look_dir else None
    if folder is None or not (folder / "run.sh").is_file():
        errs.append("Give the MEA_Bench_Reports folder: the one that holds run.sh.")
    if not cfg.first_look_config or not Path(cfg.first_look_config).is_file():
        errs.append("Give the report's configuration file (tower.env).")
    elif reports_root(cfg) is None:
        errs.append(f"{cfg.first_look_config} does not set REPORTS_ROOT.")
    if cfg.first_look_python and not os.access(cfg.first_look_python, os.X_OK):
        errs.append(f"The report's Python {cfg.first_look_python} does not exist here.")
    return errs


def valid_project(name: str) -> bool:
    """A project is a folder name: never a path."""
    return bool(name) and name not in (".", "..") and "/" not in name and "\x00" not in name


class FirstLook:
    """The bench's queue of first-look reports: one is built at a time."""

    def __init__(self, folder: Path, get_cfg: Callable[[], Any],
                 analysed: Optional[Callable[[str], dict[str, str]]] = None):
        self.folder = Path(folder)
        self._analysed = analysed   # project -> {date: input folder the bench analysed}
        self.logs = self.folder / "logs"
        self._state_path = self.folder / "state.json"
        self._get_cfg = get_cfg
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._queue: list[str] = []
        try:
            self._projects: dict[str, dict] = json.loads(self._state_path.read_text())
        except (OSError, ValueError):
            self._projects = {}
        for name, e in sorted(self._projects.items(), key=lambda kv: kv[1].get("requested", "")):
            if e.get("state") in ("queued", "running"):
                e.update(state="queued", why="asked for again: the bench restarted before it was built")
                self._queue.append(name)
        if self._queue:
            self._save()
            if get_cfg().first_look:
                self._start()

    # -------------------------------------------------------------- public
    def request(self, project: str, why: str) -> str:
        """Build PROJECT's report. "queued", or "again" if it is being built now."""
        if not valid_project(project):
            raise ValueError(f"Not a project name: {project!r}")
        with self._lock:
            e = self._projects.setdefault(project, {})
            if e.get("state") == "running":
                e["again"] = True
                result = "again"
            else:
                if project not in self._queue:
                    self._queue.append(project)
                e.update(state="queued", requested=_now(), why=why)
                result = "queued"
            self._save()
        self._start()
        return result

    def kick(self) -> None:
        """Build what is waiting: after the reports are switched on again."""
        with self._lock:
            waiting = bool(self._queue)
        if waiting:
            self._start()

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {name: dict(e) for name, e in self._projects.items()}

    def log_path(self, project: str) -> Path:
        return self.logs / f"{project}.log"

    # ------------------------------------------------------------- the queue
    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._projects, indent=2))
        tmp.replace(self._state_path)

    def _start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._work, name="mea-first-look", daemon=True)
            self._thread.start()

    def _work(self) -> None:
        while True:
            with self._lock:
                if not self._queue or lifecycle.SHUTDOWN.is_set():
                    self._thread = None
                    return
                project = self._queue.pop(0)
                e = self._projects[project]
                e.update(state="running", started=_now(), again=False)
                for k in ("error", "exit", "seconds"):
                    e.pop(k, None)
                self._save()
            LOG.info("First-look report for %s: building", project)
            try:
                result = self._build(project)
            except lifecycle.ShutdownCut:
                # Left "running": the next start asks for it again.
                LOG.warning("First-look report for %s: left for the next start", project)
                with self._lock:
                    self._thread = None
                return
            except Exception as exc:  # noqa: BLE001 — the queue must go on
                LOG.exception("First-look report for %s", project)
                result = {"state": "failed", "error": f"The bench could not start it: {exc}"}
            with self._lock:
                e = self._projects[project]
                again = e.pop("again", False)
                e.update(result, finished=_now())
                if again and project not in self._queue:
                    e.update(state="queued", why="asked for again while it was being built")
                    self._queue.append(project)
                self._save()
            LOG.info("First-look report for %s: %s%s", project, result["state"],
                     f" — {result['error']}" if result.get("error") else "")

    def _build(self, project: str) -> dict:
        cfg = self._get_cfg()
        if not cfg.first_look:
            return {"state": "off", "error": "First-look reports were switched off before it started."}
        errs = problems(cfg)
        if errs:
            return {"state": "failed", "error": " ".join(errs)}
        self.logs.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in REPORT_SETTINGS}
        env["MPLCONFIGDIR"] = str(self.folder / "mpl")
        if cfg.first_look_python:
            env["REPORT_PYTHON"] = cfg.first_look_python
        root = self.raw_root(project)
        if root is not None:
            env["RAW_DATA_ROOT"] = str(root)
        cmd = ["bash", "run.sh", "all", project, "--config", cfg.first_look_config]
        t0 = time.time()
        try:
            # Its own process group, ended with the bench (lifecycle.ShutdownCut).
            rc, out, err = lifecycle.run(cmd, cwd=cfg.first_look_dir, env=env, timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            self._write_log(project, cmd, cfg.first_look_dir, exc.stdout, exc.stderr, "stopped")
            return {"state": "failed", "error": f"Stopped after {TIMEOUT_SECONDS // 3600} hours."}
        seconds = round(time.time() - t0)
        self._write_log(project, cmd, cfg.first_look_dir, out, err, rc)
        if rc == 0:
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            report = lines[-1] if lines else ""
            if report.startswith("/") and Path(report).is_file():
                return {"state": "done", "report": report, "exit": 0, "seconds": seconds}
            return {"state": "failed", "exit": 0, "seconds": seconds,
                    "error": "It finished but did not end with the path to report.html."}
        tail = [ln.strip() for ln in (err or out).splitlines() if ln.strip()][-3:]
        why = " / ".join(tail) or "no message"
        if rc == EXIT_INPUT_PROBLEM:
            return {"state": "failed", "exit": 2, "seconds": seconds,
                    "error": f"Configuration or input problem: {why}"}
        return {"state": "failed", "exit": rc, "seconds": seconds,
                "error": f"Stopped with exit code {rc}: {why}"}

    def raw_root(self, project: str) -> Optional[Path]:
        """This project's own RAW_DATA_ROOT: links to the date folders the bench analysed.
        None when the bench knows none, and the configuration file's root is used."""
        dates = self._analysed(project) if self._analysed else {}
        if not dates:
            return None
        root = self.folder / "raw" / project
        links = root / project / project
        links.mkdir(parents=True, exist_ok=True)
        for old in links.iterdir():
            if old.is_symlink():
                old.unlink()   # the link only, never what it points to
        for date, folder in sorted(dates.items()):
            (links / date).symlink_to(folder)
        return root

    def _write_log(self, project, cmd, cwd, out, err, code) -> None:
        def text(s):
            return s.decode(errors="replace") if isinstance(s, bytes) else (s or "")
        self.log_path(project).write_text(
            f"$ cd {cwd} && {' '.join(cmd)}\n\n--- stdout\n{text(out)}\n--- stderr\n{text(err)}\n"
            f"--- exit {code} at {_now()}\n")
