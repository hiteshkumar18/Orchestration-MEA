#!/usr/bin/env python3
"""
Old projects from the lab's master sheet, analysed whenever the bench is free.

The master sheet (MaxTwo_Project_Master_Sheet_VERIFIED.xlsx, in raw_data on
the NAS) lists every project the lab has recorded and the folder it is in.
Most of those dates were never analysed. This module works through them, one
date at a time, in the time nobody else needs:

* ``read_sheet`` reads the sheet. Its paths were written on another computer
  (``/sessions/<name>/mnt/raw_data/...``), so everything up to ``raw_data/``
  is replaced by the folder the sheet itself is in. Only MaxTwo rows are kept
  (``rbs_maxtwo_desktop``): the pipeline is built around MaxTwo plates.
* ``MasterDB`` is the master database: one row per date folder, with what is
  known about it (waiting, running, paused, done, failed, nothing to analyse).
  A date counts as done when the lab results folder has its results, whoever
  made them. SQLite, in the bench's work folder; nothing is written on the NAS.
* ``Feeder`` is one loop for the whole server. Every few seconds it

  - stops an old date ("preempts" it) when a person's date is waiting for a
    Network slot and every slot is taken. The old date goes back to the front
    of its line and later carries on: finished wells are kept (well_gate.py);
  - starts the next old date, oldest first, when a Network slot is free and
    nobody's date is waiting. Old dates run Network and Activity scan, spike
    detection only (Watcher.dispatch(backfill=True)), on this computer.

The NAS is only ever read: the sheet is opened read-only and date folders are
listed. Old dates never jump ahead of anyone: they wait at the back of the
line (Watcher._place_in_line) and are stopped for anyone who arrives.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import lifecycle
import tabular
from watcher import JOB_ACTIVITY, JOB_NETWORK, Watcher, find_recordings, path_is_within

LOG = logging.getLogger("mea.watcher")


def _when(iso: Optional[str]) -> float:
    """A saved timestamp as seconds; 0 when there is none."""
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else 0.0
    except ValueError:
        return 0.0

DEFAULT_SHEET = "/mnt/benshalom-nas/raw_data/MaxTwo_Project_Master_Sheet_VERIFIED.xlsx"
# Who an old date is credited to on the page and in the run history.
MASTER_USER = {"name": "Master sheet", "email": ""}
MAXTWO = "rbs_maxtwo_desktop"
SIX = re.compile(r"^(\d\d)(\d\d)(\d\d)$")


def is_date(name: str) -> bool:
    """A recording-date folder, YYMMDD. MaxWell's recording numbers are six
    digits too (000014), and old layouts keep them without a date above."""
    m = SIX.match(name)
    return bool(m) and 18 <= int(m[1]) <= 40 and 1 <= int(m[2]) <= 12 and 1 <= int(m[3]) <= 31
# How far below a sheet's folder to look for date folders: <project>/<date>,
# <project>/<project>/<date>, and a lab folder holding projects.
DEPTH = 3
IN_FLIGHT = ("dispatched", "queued", "running")
# This many Master Sheet dates failing one after another means something is
# wrong with the bench or the disks, not with the dates: it pauses itself
# rather than mark the whole sheet failed.
FAIL_STREAK = 3
# States a date can be in. "paused": stopped for someone's date, by a restart
# or by Stop all; it goes first when there is room again. "left_out": its
# project was taken off the list on the Old projects page.
STATES = ("waiting", "running", "paused", "held", "done", "failed", "nothing", "skipped",
          "left_out", "gone")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# The sheet
# --------------------------------------------------------------------------- #
def trim_path(raw: str, root: Path) -> Optional[Path]:
    """The sheet's path as it is on this computer: everything up to
    ``raw_data/`` is replaced by `root`, the folder the sheet is in. None when
    the path does not go through raw_data."""
    m = re.search(r"(^|/)raw_data/(.+)$", (raw or "").strip())
    if not m:
        return None
    return root / m.group(2).strip("/")


def read_sheet(path: Path) -> list[dict]:
    """The project rows of the master sheet: name, folder on this computer,
    the path as written, and the computer it was recorded on.

    The table is found by its header (a row naming "Filepath"), wherever it
    starts; other sheets (the legend) are ignored.
    """
    path = Path(path)
    rows: list[dict] = []
    for _sheet, grid in tabular.read_grids(path):
        head = None
        for i, row in enumerate(grid):
            names = [str(c).strip().lower() if c is not None else "" for c in row]
            if "filepath" in names:
                head = (i, names)
                break
        if head is None:
            continue
        i, names = head
        col = {n: names.index(n) for n in names if n}
        name_col = next((col[n] for n in ("project name", "project") if n in col), None)
        drive_col = col.get("drive/computer")
        for row in grid[i + 1:]:
            cell = lambda c: (str(row[c]).strip() if c is not None and c < len(row)  # noqa: E731
                              and row[c] is not None else "")
            raw = cell(col["filepath"])
            if not raw:
                continue
            folder = trim_path(raw, path.parent)
            rows.append({"name": cell(name_col) or (folder.name if folder else raw),
                         "raw": raw, "folder": str(folder) if folder else "",
                         "drive": cell(drive_col)})
    return rows


def is_maxtwo(row: dict, root: Path) -> bool:
    folder = row.get("folder") or ""
    try:
        rel = Path(folder).relative_to(root)
    except ValueError:
        return False
    return bool(rel.parts) and rel.parts[0] == MAXTWO


def find_dates(folder: Path, depth: int = DEPTH) -> list[Path]:
    """Date folders (YYMMDD) at or below `folder`, at most `depth` levels
    down. A date folder is not looked into, nor is a recording-number folder
    (six digits, not a date); hidden folders are skipped."""
    folder = Path(folder)
    if is_date(folder.name):
        return [folder]
    found: list[Path] = []
    level = [folder]
    for _ in range(depth):
        nxt = []
        for d in level:
            try:
                kids = sorted((e for e in os.scandir(d) if e.is_dir() and not e.name.startswith(".")),
                              key=lambda e: e.name)
            except OSError:
                continue
            for e in kids:
                if is_date(e.name):
                    found.append(Path(e.path))
                elif not SIX.match(e.name):
                    nxt.append(Path(e.path))
        level = nxt
        if not level:
            break
    return sorted(found)


# --------------------------------------------------------------------------- #
# What a date still needs
# --------------------------------------------------------------------------- #
def needs(w: Watcher, date: Path) -> dict[str, str]:
    """For each analysis: "none" (no recordings for it), "done" (the lab
    results folder has its results) or "todo"."""
    cfg = w.cfg
    out: dict[str, str] = {}
    for job, sub in ((JOB_NETWORK, cfg.assay_subfolder), (JOB_ACTIVITY, cfg.activity_subfolder)):
        recs = find_recordings(date, cfg.h5_glob, sub)
        if not recs:
            out[job] = "none"
            continue
        prev = w.previous_analysis(date, job)
        if prev and prev.get("output_exists"):
            out[job] = "done"
            continue
        base = cfg.result_dir_for(date, job)
        out[job] = "done" if base and all(_has_results(Path(base), date, r, job) for r in recs) \
            else "todo"
    return out


def _has_results(base: Path, date: Path, rec: Path, job: str) -> bool:
    """Whether one recording's results are in the results folder.

    Network: <output>/<project>/<date>/<chip>/Network/<run>/<well>, every well
    folder with its network_results.json. Activity scan:
    <activity output>/<date>/<chip>/<run>/summary.json."""
    rel = rec.relative_to(date)
    try:
        if job == JOB_NETWORK:
            wells = [d for d in (base / rel.parent).iterdir()
                     if d.is_dir() and d.name.startswith("well")]
            return bool(wells) and all((d / "network_results.json").is_file() for d in wells)
        return (base / rel.parts[0] / rel.parent.name / "summary.json").is_file()
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# The master database
# --------------------------------------------------------------------------- #
SCHEMA = """
CREATE TABLE IF NOT EXISTS dates (
    path        TEXT PRIMARY KEY,   -- the date folder on the NAS
    project     TEXT,               -- its parent folder: where its results go
    date        TEXT,               -- YYMMDD, the order they are worked through
    sheet_name  TEXT,               -- the project as the sheet names it
    sheet_path  TEXT,               -- the folder the sheet gives for it
    state       TEXT NOT NULL DEFAULT 'waiting',
    detail      TEXT,
    network     TEXT,               -- none | todo | done | failed
    activity    TEXT,
    in_sheet    INTEGER NOT NULL DEFAULT 1,
    first_seen  TEXT,
    updated     TEXT,
    finished    TEXT
);
CREATE INDEX IF NOT EXISTS dates_state ON dates(state, date);
CREATE TABLE IF NOT EXISTS sheet_rows (
    name    TEXT,
    folder  TEXT,
    raw     TEXT,
    drive   TEXT,
    dates   INTEGER,
    note    TEXT,
    PRIMARY KEY (name, folder)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class MasterDB:
    """Every date of every project on the master sheet, and what is known
    about it. Thread-safe; written by the feeder, read by the page."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)

    # -- meta --
    def meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            r = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default

    def set_meta(self, **kv: Any) -> None:
        with self._lock:
            for k, v in kv.items():
                if v is None:
                    self._db.execute("DELETE FROM meta WHERE key=?", (k,))
                else:
                    self._db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                     (k, str(v)))

    # -- dates --
    def sync_sheet(self, rows: list[dict], dates_of: dict[str, list[Path]]) -> dict:
        """Take in the sheet as read now. New dates start as waiting; what is
        known about the others is kept. Dates no longer under any sheet row
        are marked gone (results, if any, are not touched)."""
        now = _now()
        seen: set[str] = set()
        added = 0
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.execute("DELETE FROM sheet_rows")
                for r in rows:
                    dates = dates_of.get(r["folder"], [])
                    note = r.get("note") or ("" if dates else "no date folders found")
                    self._db.execute(
                        "INSERT OR REPLACE INTO sheet_rows(name, folder, raw, drive, dates, note) "
                        "VALUES (?,?,?,?,?,?)",
                        (r["name"], r["folder"], r["raw"], r["drive"], len(dates), note))
                    for d in dates:
                        p = str(d)
                        if p in seen:
                            continue
                        seen.add(p)
                        cur = self._db.execute("UPDATE dates SET in_sheet=1, sheet_name=?, sheet_path=?, "
                                               "state=CASE WHEN state='gone' THEN 'waiting' ELSE state END "
                                               "WHERE path=?", (r["name"], r["folder"], p))
                        if cur.rowcount == 0:
                            self._db.execute(
                                "INSERT INTO dates(path, project, date, sheet_name, sheet_path, state, "
                                "first_seen, updated) VALUES (?,?,?,?,?,'waiting',?,?)",
                                (p, d.parent.name, d.name, r["name"], r["folder"], now, now))
                            added += 1
                gone = 0
                for (p,) in self._db.execute("SELECT path FROM dates WHERE in_sheet=1").fetchall():
                    if p not in seen:
                        self._db.execute("UPDATE dates SET in_sheet=0, updated=?, state=CASE WHEN "
                                         "state IN ('done','running') THEN state ELSE 'gone' END "
                                         "WHERE path=?", (now, p))
                        gone += 1
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return {"dates": len(seen), "added": added, "gone": gone}

    def set_state(self, path: str, state: str, detail: Optional[str] = None, **cols: Any) -> None:
        sets = {"state": state, "detail": detail, "updated": _now(), **cols}
        if state in ("done", "failed", "nothing"):
            with self._lock:
                was = self._db.execute("SELECT state FROM dates WHERE path=?", (path,)).fetchone()
            if not was or was["state"] != state:
                sets.setdefault("finished", _now())
        with self._lock:
            self._db.execute(f"UPDATE dates SET {', '.join(f'{k}=?' for k in sets)} WHERE path=?",
                             (*sets.values(), path))

    def last_finished(self, n: int, since: str = "") -> list[dict]:
        """The last `n` dates to finish (done or failed) after `since`, newest first."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM dates WHERE state IN ('done','failed') AND finished > ? "
                                    "ORDER BY finished DESC LIMIT ?", (since, n)).fetchall()
        return [dict(r) for r in rows]

    def get(self, path: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM dates WHERE path=?", (path,)).fetchone()
        return dict(r) if r else None

    def next_up(self, limit: int = 20, offset: int = 0, first: tuple = ()) -> list[dict]:
        """Dates to start, in order: the projects to do first, then the rest;
        within each, paused dates (started already) before waiting ones, and
        the oldest date first."""
        first = list(first)
        # An expression, not a bare 0: SQLite reads "ORDER BY 0" as a column number.
        mark = f"sheet_name IN ({','.join('?' * len(first))})" if first else "0=1"
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM dates WHERE in_sheet=1 AND state IN ('paused','waiting') "
                f"ORDER BY {mark} DESC, state='waiting', date, project, path LIMIT ? OFFSET ?",
                (*first, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def apply_skip(self, skip: tuple = ()) -> None:
        """Dates of projects left out stop waiting; those of projects put back
        wait again. Dates running or finished are left as they are."""
        skip, now = list(skip), _now()
        q = ",".join("?" * len(skip))
        with self._lock:
            if skip:
                self._db.execute(f"UPDATE dates SET state='left_out', detail='left out of old projects', "
                                 f"updated=? WHERE sheet_name IN ({q}) AND state IN ('waiting','paused')",
                                 (now, *skip))
            self._db.execute("UPDATE dates SET state='waiting', detail=NULL, updated=? WHERE "
                             "state='left_out'" + (f" AND sheet_name NOT IN ({q})" if skip else ""),
                             (now, *skip))

    def projects(self) -> list[dict]:
        """Each project on the sheet, as the sheet names it: its folders and
        how far its dates have got."""
        with self._lock:
            rows = self._db.execute("SELECT sheet_name, sheet_path, state, COUNT(*) AS n FROM dates "
                                    "WHERE in_sheet=1 GROUP BY sheet_name, sheet_path, state").fetchall()
            sheet = self._db.execute("SELECT name, folder FROM sheet_rows").fetchall()
        out: dict[str, dict] = {}
        for r in sheet:
            p = out.setdefault(r["name"], {"name": r["name"], "folders": [], "counts": {}, "dates": 0})
            if r["folder"] and r["folder"] not in p["folders"]:
                p["folders"].append(r["folder"])
        for r in rows:
            p = out.setdefault(r["sheet_name"], {"name": r["sheet_name"], "folders": [], "counts": {},
                                                 "dates": 0})
            p["counts"][r["state"]] = p["counts"].get(r["state"], 0) + r["n"]
            p["dates"] += r["n"]
        return sorted(out.values(), key=lambda p: p["name"].lower())

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute("SELECT state, COUNT(*) AS n FROM dates WHERE in_sheet=1 "
                                    "GROUP BY state").fetchall()
        return {r["state"]: r["n"] for r in rows}

    def list(self, state: str = "", q: str = "", limit: int = 200, offset: int = 0,
             newest: bool = False, sheet: str = "") -> dict:
        """Dates by state and text, oldest recording first; `newest`: the
        most recently finished first; `sheet`: one project, as the sheet
        names it."""
        where, args = ["in_sheet=1"], []
        if sheet:
            where.append("sheet_name = ?")
            args.append(sheet)
        if state:
            states = [s for s in state.split(",") if s in STATES]
            if states:
                where.append(f"state IN ({','.join('?' * len(states))})")
                args += states
        if q:
            where.append("(path LIKE ? OR project LIKE ? OR sheet_name LIKE ?)")
            args += [f"%{q}%"] * 3
        sql = " WHERE " + " AND ".join(where)
        with self._lock:
            total = self._db.execute(f"SELECT COUNT(*) FROM dates{sql}", args).fetchone()[0]
            order = "finished DESC, date, project, path" if newest else "date, project, path"
            rows = self._db.execute(f"SELECT * FROM dates{sql} ORDER BY {order} "
                                    "LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
        return {"total": total, "dates": [dict(r) for r in rows]}

    def sheet_rows(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(
                "SELECT * FROM sheet_rows ORDER BY name, folder").fetchall()]

    def retry(self, paths: list[str]) -> int:
        """Failed (or held) dates back in line, for when the cause is fixed."""
        n = 0
        with self._lock:
            for p in paths:
                n += self._db.execute("UPDATE dates SET state='waiting', detail=NULL, updated=? "
                                      "WHERE path=? AND state IN ('failed','held','skipped')",
                                      (_now(), p)).rowcount
        return n


# --------------------------------------------------------------------------- #
# The loop
# --------------------------------------------------------------------------- #
class Feeder:
    """Starts old dates when the bench is free, and stops them for people.

    `get_watcher` returns the server's current Watcher: saving the settings
    can replace it, so it is fetched on every pass rather than kept.
    """

    TICK = 5.0
    SHEET_CHECK = 600.0        # look for a changed sheet this often
    SHEET_REREAD = 86400.0     # and read it again anyway once a day
    CHECK_BUDGET = 20.0        # seconds a pass may spend checking dates

    def __init__(self, get_watcher: Callable[[], Watcher], db: MasterDB):
        self.get_watcher = get_watcher
        self.db = db
        self.status = "starting"
        self.reading = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._read_lock = threading.Lock()
        self._sheet_checked = 0.0

    # -- life --
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="mea-old-projects", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                LOG.exception("Old projects: a pass failed; trying again shortly")
            self._wake.wait(self.TICK)
            self._wake.clear()

    # -- pause (Stop all) --
    @property
    def paused_by(self) -> Optional[str]:
        return self.db.meta("paused_by")

    def pause(self, by: str) -> None:
        self.db.set_meta(paused_by=by or "someone", paused_at=_now())
        LOG.warning("Master Sheet paused by %s; it carries on when someone presses Carry on", by)

    def carry_on(self) -> None:
        # Failures before this do not count towards pausing again.
        self.db.set_meta(paused_by=None, paused_at=None, carried_on_at=_now())
        self.wake()

    def check_failures(self) -> bool:
        """Pause when the last FAIL_STREAK dates to finish all failed. True if
        it paused now."""
        if self.paused_by:
            return False
        since = self.db.meta("carried_on_at") or ""
        last = self.db.last_finished(FAIL_STREAK, since)
        if len(last) < FAIL_STREAK or any(r["state"] != "failed" for r in last):
            return False
        self.pause(f"the bench itself, after {FAIL_STREAK} dates in a row failed "
                   f"(last: {last[0]['project']} {last[0]['date']}: {(last[0]['detail'] or '')[:120]})")
        return True

    # -- one pass --
    def tick(self) -> None:
        w = self.get_watcher()
        self.sync_runs(w)
        # Stopping old dates for people does not wait for the switch: old
        # dates may still be running after it was turned off.
        self.preempt_for_people(w)
        cfg = w.cfg
        self.db.apply_skip(tuple(cfg.backfill_skip))
        self.check_failures()
        if not cfg.backfill_enabled:
            self.status = "off"
            return
        self.maybe_read_sheet(cfg)
        why = self.blocked(w)
        self.status = why or "ready"
        if not why:
            self.feed(w)

    def blocked(self, w: Watcher) -> Optional[str]:
        """Why no old date may start now, in words for the page; None if one may."""
        cfg = w.cfg
        if lifecycle.SHUTDOWN.is_set():
            return "the bench is shutting down"
        if self.paused_by:
            return f"paused by {self.paused_by}"
        if cfg.dry_run:
            return "test mode is on"
        if self.reading and not self.db.counts():
            return "reading the master sheet"
        if self.db.meta("read_error") and not self.db.counts():
            return f"the master sheet could not be read: {self.db.meta('read_error')}"
        try:
            free = shutil.disk_usage(cfg.output_dir).free / 2**30
        except OSError as exc:
            return f"the results folder cannot be reached ({exc})"
        if free < cfg.backfill_min_free_gb:
            return (f"the results disk has {free:.0f} GB free, less than the "
                    f"{cfg.backfill_min_free_gb:.0f} GB old projects must leave")
        return None

    # -- the sheet --
    def maybe_read_sheet(self, cfg) -> None:
        now = time.time()
        if now - self._sheet_checked < self.SHEET_CHECK and self.db.counts():
            return
        self._sheet_checked = now
        sheet = Path(cfg.backfill_sheet or DEFAULT_SHEET)
        try:
            mtime = str(sheet.stat().st_mtime)
        except OSError as exc:
            self.db.set_meta(read_error=f"{sheet}: {exc.strerror or exc}")
            return
        last = float(self.db.meta("last_read_at", 0) or 0)
        if (mtime != self.db.meta("sheet_mtime") or self.db.meta("sheet") != str(sheet)
                or now - last > self.SHEET_REREAD):
            self.read_sheet_now(sheet, background=True)

    def read_sheet_now(self, sheet: Optional[Path] = None, background: bool = False) -> bool:
        """Read the sheet and list every date folder under its rows. Takes a
        few minutes on the NAS; False if a read is already going."""
        if sheet is None:
            sheet = Path(self.get_watcher().cfg.backfill_sheet or DEFAULT_SHEET)
        if not self._read_lock.acquire(blocking=False):
            return False
        if background:
            threading.Thread(target=self._read, args=(Path(sheet),), name="mea-master-sheet",
                             daemon=True).start()
        else:
            self._read(Path(sheet))
        return True

    def _read(self, sheet: Path) -> None:
        self.reading = True
        started = time.time()
        try:
            mtime = str(sheet.stat().st_mtime)
            rows = read_sheet(sheet)
            root = sheet.parent
            maxtwo = []
            for r in rows:
                if not r["folder"]:
                    r["note"] = "the path does not go through raw_data"
                elif not is_maxtwo(r, root):
                    continue
                elif not Path(r["folder"]).is_dir():
                    r["note"] = "folder not found"
                maxtwo.append(r)
            dates_of = {r["folder"]: find_dates(Path(r["folder"])) for r in maxtwo
                        if r["folder"] and not r.get("note")}
            res = self.db.sync_sheet(maxtwo, dates_of)
            self.db.set_meta(sheet=str(sheet), sheet_mtime=mtime, last_read_at=time.time(),
                             last_read=_now(), read_error=None, sheet_rows=len(rows),
                             maxtwo_rows=len(maxtwo))
            LOG.info("Master sheet read in %.0f s: %d MaxTwo row(s) of %d, %d date folder(s) "
                     "(%d new, %d no longer listed)", time.time() - started, len(maxtwo),
                     len(rows), res["dates"], res["added"], res["gone"])
        except Exception as exc:  # noqa: BLE001
            self.db.set_meta(read_error=f"{type(exc).__name__}: {exc}", last_read_at=time.time())
            LOG.exception("Could not read the master sheet %s", sheet)
        finally:
            self.reading = False
            self._read_lock.release()
            self.wake()

    # -- runs -> database --
    # States the Master Sheet decides itself, not by following a run.
    SETTLED = ("waiting", "done", "nothing", "left_out")

    def sync_runs(self, w: Watcher) -> None:
        """Bring the database up to date with the old dates the bench has run."""
        entries = w.state.all()
        by_date: dict[str, dict[str, dict]] = {}
        for key, e in entries.items():
            if e.get("backfill"):
                folder, job = key.rsplit("::", 1)
                by_date.setdefault(folder, {})[job] = e
        # A date a person analysed themselves while it was waiting here: once
        # their run has ended, check it again (it is most likely done now).
        for row in self.db.list(state="running", limit=10000)["dates"]:
            if row["path"] in by_date:
                continue
            ours = [e for k, e in entries.items() if k.rsplit("::", 1)[0] == row["path"]]
            if not any(e.get("status") in IN_FLIGHT for e in ours):
                self.db.set_state(row["path"], "waiting", None)
        for folder, jobs in by_date.items():
            row = self.db.get(folder)
            if row is None:
                continue
            # A date settled here after its runs had all ended (put back in
            # line after a failure, found done in the results folder) keeps
            # that: going by those runs would undo it, and count their
            # failure again. Every way a run ends stamps completed_at. A date
            # marked running always follows its runs, even one that ended
            # before it was marked.
            ended = [_when(e.get("completed_at")) for e in jobs.values()]
            if (row["state"] in self.SETTLED and all(ended)
                    and not any(e.get("status") in IN_FLIGHT for e in jobs.values())
                    and max(ended) <= _when(row["updated"])):
                continue
            state, detail, cols = self._date_state(jobs)
            if (state, detail) != (row["state"], row["detail"]) or any(
                    row.get(k) != v for k, v in cols.items()):
                self.db.set_state(folder, state, detail, **cols)

    @staticmethod
    def _date_state(jobs: dict[str, dict]) -> tuple[str, Optional[str], dict]:
        cols = {job: {"done": "done", "failed": "failed"}.get(e.get("status"), "todo")
                for job, e in jobs.items()}
        sts = {job: e.get("status") for job, e in jobs.items()}
        cancelled = {job for job, e in jobs.items() if e.get("status") == "failed"
                     and str(e.get("error") or "").startswith("cancelled")}
        if any(s in IN_FLIGHT for s in sts.values()):
            return "running", None, cols
        if any(s == "held" for s in sts.values()):
            return "held", "put on hold by a person; resume it from Progress", cols
        if cancelled or any(s in ("preempted", "interrupted") for s in sts.values()):
            return "paused", "stopped part way; it carries on when there is room", cols
        failed = [e for e in jobs.values() if e.get("status") == "failed"]
        if failed:
            return "failed", str(failed[0].get("error") or "the analysis failed")[:500], cols
        if all(s == "done" for s in sts.values()):
            return "done", "analysed from the master sheet", cols
        return "waiting", None, cols

    # -- preemption --
    # How long a person's date may wait in the cluster's own queue before an
    # old date gives up its computer. A date waits there a few seconds even
    # when a computer is free.
    QUEUE_GRACE = 60

    def _people_waiting(self, w: Watcher, entries: dict, grace: float = 0) -> tuple[list[str], list[str]]:
        """People's Network dates that wait: for one of the bench's slots, and
        (on the cluster) in Slurm's own queue for a computer."""
        in_line = [k for k in w.line_now(JOB_NETWORK) if not w.is_backfill(k)]
        now = time.time()
        in_queue = [k for k, e in entries.items()
                    if k.endswith("::" + JOB_NETWORK) and not w.is_backfill(k)
                    and e.get("status") == "queued" and e.get("slurm_job_id")
                    and now - _when(e.get("slurm_sent_at")) >= grace]
        return in_line, in_queue

    def preempt_for_people(self, w: Watcher) -> list[str]:
        """Stop old dates while a person's date waits for what they hold: a
        Network slot, or on the cluster a computer. Old dates still waiting
        in the cluster's queue go first (they have done nothing yet, and
        would start before a person's date sent after them); then the most
        recently started, which has done least."""
        entries = w.state.all()
        in_line, in_queue = self._people_waiting(w, entries, self.QUEUE_GRACE)
        if not in_line and not in_queue:
            return []
        stopping = [k for k in w.being_preempted() if k.endswith("::" + JOB_NETWORK)]
        old = {k: e for k, e in entries.items()
               if k.endswith("::" + JOB_NETWORK) and w.is_backfill(k) and k not in stopping}
        pending = [k for k, e in old.items() if e.get("status") == "queued"]
        running = sorted((k for k, e in old.items() if e.get("status") == "running"),
                         key=lambda k: old[k].get("started_at") or "", reverse=True)
        free = max(0, w.slot_count(JOB_NETWORK) - w.slots_in_use(JOB_NETWORK))
        # A slot for each person in line, a computer for each in the cluster's queue.
        need = max(0, len(in_line) - free - len(pending)) + len(in_queue) - len(stopping)
        done = [k for k in pending + running[:max(0, need)] if w.preempt(k)]
        if done:
            LOG.info("Old projects: paused %s for %s",
                     ", ".join(Path(k.rsplit("::", 1)[0]).name for k in done),
                     ", ".join(Path(k.rsplit('::', 1)[0]).name for k in in_line + in_queue))
        return done

    # -- feeding --
    def feed(self, w: Watcher) -> Optional[str]:
        """Start the next old date if a Network slot is free and nobody's
        date is waiting. Returns the date started, if any."""
        line = w.line_now(JOB_NETWORK)
        if line:          # anyone waiting, a person or an old date already started
            return None
        if any(k.endswith("::" + JOB_NETWORK) and not w.is_backfill(k)
               and e.get("status") in ("dispatched", "queued") for k, e in w.state.all().items()):
            # A person's date not running yet: in line, being got ready for
            # the cluster, or in its queue. An old date started now could be
            # sent to the cluster first and take the computer it needs.
            return None
        if w.slots_in_use(JOB_NETWORK) + len(w.being_preempted()) >= w.slot_count(JOB_NETWORK):
            return None
        entries = w.state.all()
        watched = [Path(p) for p in w.cfg.watched(include_paused=True)]
        deadline = time.time() + self.CHECK_BUDGET
        offset = 0
        while time.time() < deadline:
            batch = self.db.next_up(limit=20, offset=offset, first=tuple(w.cfg.backfill_first))
            if not batch:
                return None
            for row in batch:
                if time.time() >= deadline:
                    return None
                started = self._try(w, row, entries, watched)
                if started:
                    return started
            # Rows that stayed waiting (skipped for now) are passed over.
            offset += sum(1 for r in batch if (self.db.get(r["path"]) or {}).get("state")
                          in ("waiting", "paused"))
        return None

    def _try(self, w: Watcher, row: dict, entries: dict, watched: list[Path]) -> Optional[str]:
        """Check one date and start what it still needs. The date's state is
        updated whatever the outcome."""
        path = row["path"]
        date = Path(path)
        keys = {job: w.state_key(date.resolve(), job) for job in (JOB_NETWORK, JOB_ACTIVITY)}
        mine = {job: entries.get(k, {}) for job, k in keys.items()}
        busy = [e for e in mine.values() if e.get("status") in IN_FLIGHT]
        if busy:
            # Someone queued it themselves (or it is already ours and running).
            if not all(e.get("backfill") for e in busy):
                self.db.set_state(path, "running", f"being analysed for {busy[0].get('started_by') or 'someone'}")
            return None
        if any(path_is_within(date, p) for p in watched):
            self.db.set_state(path, "skipped", "its project is on the watch list; "
                                               "the people watching it look after it")
            return None
        if not date.is_dir():
            self.db.set_state(path, "gone", "the folder is not there any more")
            return None
        try:
            need = needs(w, date)
        except OSError as exc:
            self.db.set_state(path, row["state"], f"could not be read just now: {exc}")
            return None
        cols = {"network": need[JOB_NETWORK], "activity": need[JOB_ACTIVITY]}
        todo = [job for job in (JOB_NETWORK, JOB_ACTIVITY) if need[job] == "todo"]
        if not todo:
            if all(v == "none" for v in need.values()):
                self.db.set_state(path, "nothing", "no recordings to analyse", **cols)
            else:
                self.db.set_state(path, "done", "its results are already in the results folder",
                                  **cols)
            return None
        resumed = row["state"] == "paused"
        for job in todo:
            w.dispatch(date, job, user=MASTER_USER, backfill=True,
                       detail="old project from the master sheet"
                              + (", carrying on" if resumed else ""))
        self.db.set_state(path, "running", None, **cols)
        LOG.info("Old projects: %s %s/%s (%s)", "carrying on with" if resumed else "started",
                 row["project"], date.name, ", ".join(todo))
        return path

    # -- for the page --
    def brief(self, w: Watcher) -> dict:
        """What the Dashboard shows: on or not and why, progress, what is next."""
        cfg = w.cfg
        counts = self.db.counts()
        return {"enabled": bool(cfg.backfill_enabled), "status": self.status,
                "paused_by": self.paused_by, "counts": counts, "total": sum(counts.values()),
                "next": self.db.next_up(limit=5, first=tuple(cfg.backfill_first)),
                "first": list(cfg.backfill_first), "skip": list(cfg.backfill_skip)}

    def summary(self, w: Watcher) -> dict:
        counts = self.db.counts()
        cfg = w.cfg
        running = []
        for key, e in w.state.all().items():
            if e.get("backfill") and e.get("status") in IN_FLIGHT + ("preempted",):
                running.append({"key": key, "folder": key.rsplit("::", 1)[0],
                                 "project": Path(key.rsplit("::", 1)[0]).parent.name,
                                 "date": Path(key.rsplit("::", 1)[0]).name,
                                 "job": e.get("job"), "status": e.get("status"),
                                 "detail": e.get("detail"), "started_at": e.get("started_at"),
                                 "worker": e.get("worker"), "run_id": e.get("run_id")})
        rows = self.db.sheet_rows()
        return {
            "enabled": bool(cfg.backfill_enabled), "status": self.status,
            "paused_by": self.paused_by, "reading": self.reading,
            "sheet": cfg.backfill_sheet or DEFAULT_SHEET,
            "last_read": self.db.meta("last_read"), "read_error": self.db.meta("read_error"),
            "sheet_rows": int(self.db.meta("sheet_rows", 0) or 0),
            "maxtwo_rows": int(self.db.meta("maxtwo_rows", 0) or 0),
            "counts": counts, "total": sum(counts.values()),
            "running": sorted(running, key=lambda r: r["key"]),
            "next": self.db.next_up(limit=10, first=tuple(cfg.backfill_first)),
            "first": list(cfg.backfill_first), "skip": list(cfg.backfill_skip),
            "failed": self.db.list(state="failed", limit=50)["dates"],
            "rows_without_dates": [r for r in rows if r["note"]],
            "min_free_gb": cfg.backfill_min_free_gb,
        }
