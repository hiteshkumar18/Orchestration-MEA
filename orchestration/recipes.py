"""
Custom pipelines ("recipes"): for each of six steps, which pipeline does it.

A person builds a recipe on the Pipelines page, saves it by name, and picks it
when adding dates (lane "custom"). Each step is done by MEA Orchestration
(MEA-Analysis, used as it is), by Varda's Nextflow pipeline, or skipped where
that makes sense:

  1. Prepare recording    read the Maxwell file      | convert to NWB
  2. Clean the signal     high-pass + local median   | Nextflow preprocessing
  3. Find spikes          per electrode, Kilosort    | Kilosort (her image)
  4. Tidy up units        merge + quality analysis   | postprocessing + curation
  5. Bursts and reports   network bursts and plots   | her reports and bursts
  6. NWB export           -                          | final NWB files

What a step hands on decides what may follow it (``choices``). Any step may
follow any other where the data allows it: MEA-Analysis reads what Nextflow
hands on (its NWB file, or the recording, sorting or analyzer of its last
sealed bundle) with SpikeInterface; Nextflow reads MEA-Analysis's reading of
the Maxwell file with its own SpikeInterface loader, and takes MEA-Analysis's
cleaned recording, sorting, tidied units or reports through the import steps
drafted for Varda's pipeline (its stages pass sealed bundles and only take
their own). Until those imports are in the pipeline the bench runs
(``import_ready``), the builder shows the choices that need them greyed out
with the reason. Spikes per electrode have no units: nothing tidies them and
Nextflow cannot report or export them.

``RecipeStore`` keeps the saved recipes in the bench's work folder (SQLite).
Results of a run go to <custom results>/<project>/<date>/<recipe folder>/, the
folder named after the recipe and a digest of its steps and settings, so
changing a recipe never mixes its results with earlier ones.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

STEPS: list[dict[str, str]] = [
    {"key": "prepare", "title": "Prepare recording"},
    {"key": "clean", "title": "Clean the signal"},
    {"key": "spikes", "title": "Find spikes"},
    {"key": "tidy", "title": "Tidy up units"},
    {"key": "reports", "title": "Bursts and reports"},
    {"key": "export", "title": "NWB export"},
]
STEP_KEYS = tuple(s["key"] for s in STEPS)

# What a step hands on. "source" is the recording on the NAS; nwb and the
# bundle kinds (prepared, sorted, analyzed, reported, exported) are Nextflow's;
# the rest are MEA-Analysis's objects in the job.
NEXTFLOW_KINDS = ("nwb", "prepared", "sorted", "analyzed", "reported", "exported")
STANDARD_KINDS = ("maxwell", "recording", "electrode_spikes", "sorting", "analyzer", "report", "electrode_report")
NO_UNITS = ("electrode_spikes", "electrode_report")
KIND_SAY = {
    "source": "the recording", "maxwell": "the Maxwell recording", "nwb": "Nextflow's NWB file",
    "recording": "MEA Orchestration's cleaned recording", "prepared": "Nextflow's cleaned recording",
    "electrode_spikes": "spikes per electrode (no units)", "sorting": "MEA Orchestration's sorted units",
    "sorted": "Nextflow's sorted units", "analyzer": "MEA Orchestration's tidied units",
    "analyzed": "Nextflow's tidied units", "report": "MEA Orchestration's reports",
    "electrode_report": "MEA Orchestration's reports of spikes per electrode",
    "reported": "Nextflow's reports", "exported": "Nextflow's NWB export",
}

# Each step's choices. `takes`: the kinds it can start from; `imports`: kinds it
# could start from once Nextflow can import outside results; `gives`: what it
# hands on (None: the same as it took, for "skip"), or per kind taken
# (`gives_from`).
BLOCKS: dict[str, list[dict[str, Any]]] = {
    "prepare": [
        {"id": "standard", "pipeline": "standard", "label": "Read the Maxwell file",
         "about": "Each well is read straight from the Maxwell recording.",
         "takes": ["source"], "gives": "maxwell"},
        {"id": "nextflow", "pipeline": "nextflow", "label": "Convert to NWB",
         "about": "Nextflow's converter writes each well as an NWB file first.",
         "takes": ["source"], "gives": "nwb"},
    ],
    "clean": [
        {"id": "standard", "pipeline": "standard", "label": "High-pass + local median reference",
         "about": "MEA-Analysis: 300 Hz high-pass filter, then a local median reference (250 µm).",
         "takes": ["maxwell", "nwb"], "gives": "recording"},
        {"id": "nextflow", "pipeline": "nextflow", "label": "Nextflow preprocessing",
         "about": "Filtering, bad-channel removal, denoising and optional motion correction.",
         "takes": ["nwb", "maxwell"], "gives": "prepared"},
    ],
    "spikes": [
        {"id": "standard_detect", "pipeline": "standard", "label": "Detect per electrode",
         "about": "Threshold crossings on each electrode (5 x noise). Minutes per well, no graphics card.",
         "takes": ["recording", "prepared"], "gives": "electrode_spikes"},
        {"id": "standard_ks4", "pipeline": "standard", "label": "Kilosort 4.1.1",
         "about": "Spike sorting with MEA-Analysis's Kilosort, on the computer's graphics card.",
         "takes": ["recording", "prepared"], "gives": "sorting", "gpu": True},
        {"id": "nextflow_ks4", "pipeline": "nextflow", "label": "Kilosort 4.0.38",
         "about": "Spike sorting with Kilosort in Nextflow's image, on the graphics card.",
         "takes": ["prepared"], "imports": ["recording"], "gives": "sorted", "gpu": True},
    ],
    "tidy": [
        {"id": "standard", "pipeline": "standard", "label": "Merge + quality analysis",
         "about": "Optional unit merging, then waveforms, templates and quality metrics.",
         "takes": ["sorting", "sorted"], "gives": "analyzer"},
        {"id": "nextflow", "pipeline": "nextflow", "label": "Postprocessing + curation",
         "about": "Quality metrics, curation and the unit classifier.",
         "takes": ["sorted"], "imports": ["sorting"], "gives": "analyzed"},
        {"id": "skip", "pipeline": None, "label": "Skip",
         "about": "Nothing to tidy: spikes per electrode have no units.",
         "takes": ["electrode_spikes"], "gives": None},
    ],
    "reports": [
        {"id": "standard", "pipeline": "standard", "label": "Network bursts and plots",
         "about": "MEA-Analysis's curation, network burst analysis, rasters and plots.",
         "takes": ["electrode_spikes", "analyzer", "analyzed"], "gives": "report",
         "gives_from": {"electrode_spikes": "electrode_report"}},
        {"id": "nextflow", "pipeline": "nextflow", "label": "Nextflow reports and bursts",
         "about": "Nextflow's report generation and burst detection.",
         "takes": ["analyzed"], "imports": ["analyzer"], "gives": "reported"},
    ],
    "export": [
        {"id": "nextflow", "pipeline": "nextflow", "label": "NWB export",
         "about": "Raw, LFP and units NWB files.",
         "takes": ["reported"], "imports": ["report"], "gives": "exported"},
        {"id": "skip", "pipeline": None, "label": "Skip", "about": "No NWB export.",
         "takes": ["report", "electrode_report", "reported"], "gives": None},
    ],
}

# Labels and notes above are shown on the page: no personal names there (the
# user, 2026-12-15).

# Settings a person may change under Advanced, per "<step>.<choice>". The
# defaults are what each pipeline does now on the bench.
SETTINGS: dict[str, list[dict[str, Any]]] = {
    "clean.nextflow": [
        {"key": "motion", "label": "Motion correction", "type": "choice", "default": "skip",
         "choices": [["skip", "Skip"], ["compute", "Compute only"], ["apply", "Compute and apply"]]},
        {"key": "denoising", "label": "Denoising", "type": "choice", "default": "cmr",
         "choices": [["cmr", "Common median reference"], ["destripe", "Destripe"]]},
        {"key": "filter_type", "label": "Filter", "type": "choice", "default": "highpass",
         "choices": [["highpass", "High-pass"], ["bandpass", "Band-pass"]]},
    ],
    "spikes.standard_ks4": [
        {"key": "batch_size", "label": "Kilosort batch size", "type": "int", "default": None,
         "min": 5000, "max": 120000, "hint": "Empty: MEA-Analysis picks it from the graphics card's memory."},
    ],
    "spikes.nextflow_ks4": [
        {"key": "batch_size", "label": "Kilosort batch size", "type": "int", "default": 25000,
         "min": 5000, "max": 120000,
         "hint": "25000 fits the 12 GB cards and gives the same result on both towers."},
    ],
    "tidy.standard": [
        {"key": "merge_units", "label": "Merge similar units (UnitMatch)", "type": "bool", "default": False},
    ],
    "reports.standard": [
        {"key": "curation", "label": "Curate units by quality first", "type": "bool", "default": True,
         "hint": "Not used for spikes per electrode."},
        {"key": "raster_sort", "label": "Raster order", "type": "choice", "default": "none",
         "choices": [["none", "As sorted"], ["firing_rate", "Firing rate"], ["location_y", "Position"],
                     ["unit_id", "Unit number"]]},
    ],
}

# The Nextflow stage each Nextflow step runs (prepare is the conversion).
NEXTFLOW_STAGE = {"clean": "preprocessing", "spikes": "sorting", "tidy": "analysis",
                  "reports": "reporting", "export": "export"}
STAGE_KIND = {"preprocessing": "prepared", "sorting": "sorted", "analysis": "analyzed",
              "reporting": "reported", "export": "exported"}

DEFAULT_STEPS = {"prepare": "standard", "clean": "standard", "spikes": "standard_detect",
                 "tidy": "skip", "reports": "standard", "export": "skip"}


def block(step: str, choice: str) -> Optional[dict]:
    return next((b for b in BLOCKS.get(step, []) if b["id"] == choice), None)


def gives(b: dict, kind: str) -> str:
    """What block `b` hands on when it starts from `kind`."""
    return (b.get("gives_from") or {}).get(kind) or b["gives"] or kind


def default_settings(steps: dict[str, str]) -> dict[str, dict[str, Any]]:
    """Every setting of the chosen blocks at its default."""
    out = {}
    for step in STEP_KEYS:
        name = f"{step}.{steps.get(step)}"
        if name in SETTINGS:
            out[name] = {s["key"]: s["default"] for s in SETTINGS[name]}
    return out


def choices(steps: dict[str, str], import_ready: bool = False) -> list[dict[str, Any]]:
    """For each step, every choice and whether it can follow the steps before
    it, with the reason when not. Later steps are judged as if the earlier
    choices stand; after an impossible choice they say to fix that first."""
    kind: Optional[str] = "source"
    broken: Optional[str] = None
    out = []
    for s in STEPS:
        key = s["key"]
        options = []
        for b in BLOCKS[key]:
            why = None
            if broken:
                why = f"Change {broken} first."
            elif kind not in b["takes"]:
                if import_ready and kind in b.get("imports", []):
                    why = None
                elif kind in b.get("imports", []):
                    why = (f"Nextflow cannot start from {KIND_SAY[kind]} yet: it needs an import step "
                           "in the Nextflow pipeline (drafted, not available).")
                elif b["pipeline"] == "nextflow" and kind in NO_UNITS:
                    why = "Nextflow needs sorted units here: spikes per electrode have none."
                elif b["id"] == "skip" and kind in ("sorting", "sorted"):
                    why = "Sorted units need tidying before their reports."
                else:
                    why = f"It cannot start from {KIND_SAY[kind]}."
            options.append({"id": b["id"], "pipeline": b["pipeline"], "label": b["label"],
                            "about": b["about"], "ok": why is None, "why": why,
                            "gpu": bool(b.get("gpu")), "settings": SETTINGS.get(f"{key}.{b['id']}", [])})
        chosen = next((o for o in options if o["id"] == steps.get(key)), None)
        out.append({**s, "choice": steps.get(key), "options": options,
                    "ok": bool(chosen and chosen["ok"]),
                    "why": (None if chosen and chosen["ok"] else chosen["why"] if chosen
                            else "Pick one.")})
        if not broken and not (chosen and chosen["ok"]):
            broken = f"“{s['title']}”"
        elif not broken:
            kind = gives(block(key, steps[key]), kind)
    return out


def problems(steps: dict[str, str], import_ready: bool = False) -> list[str]:
    """What stops this recipe from running, in plain words; [] when it can."""
    return [f"{c['title']}: {c['why']}" for c in choices(steps, import_ready) if not c["ok"]]


def clean_settings(steps: dict[str, str], settings: Optional[dict]) -> dict[str, dict[str, Any]]:
    """The settings of the chosen blocks, each checked against its spec;
    anything missing or unknown falls back to the default. ValueError for a
    value out of range."""
    out = default_settings(steps)
    for name, values in (settings or {}).items():
        if name not in out or not isinstance(values, dict):
            continue
        for spec in SETTINGS[name]:
            if spec["key"] not in values:
                continue
            v = values[spec["key"]]
            label = spec["label"]
            if spec["type"] == "bool":
                v = bool(v)
            elif spec["type"] == "choice":
                if v not in [c[0] for c in spec["choices"]]:
                    raise ValueError(f"{label}: not one of the choices.")
            elif spec["type"] == "int":
                if v in (None, ""):
                    if spec["default"] is not None:
                        raise ValueError(f"{label}: please enter a number.")
                    v = None
                else:
                    try:
                        v = int(v)
                    except (TypeError, ValueError):
                        raise ValueError(f"{label}: please enter a whole number.")
                    if not spec.get("min", v) <= v <= spec.get("max", v):
                        raise ValueError(f"{label}: between {spec['min']} and {spec['max']}.")
            out[name][spec["key"]] = v
    return out


def digest(steps: dict[str, str], settings: dict) -> str:
    """Six hex characters that change whenever what the recipe does changes."""
    text = json.dumps({"steps": {k: steps.get(k) for k in STEP_KEYS}, "settings": settings}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:6]


def folder_name(recipe: dict) -> str:
    """The recipe's results folder inside a date's custom results."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", recipe.get("name") or "recipe").strip("-")[:40] or "recipe"
    return f"{slug}-{digest(recipe['steps'], recipe['settings'])}"


# Nextflow's bundle kinds in order, what each stage needs before it, and the
# MEA Orchestration object an import turns into each kind.
SEALED = ("prepared", "sorted", "analyzed", "reported")
NEEDS = {"spikes": "prepared", "tidy": "sorted", "reports": "analyzed", "export": "reported"}
IMPORT_FROM = {"prepared": "recording", "sorted": "sorting", "analyzed": "tidied", "reported": "report"}


def plan(recipe: dict) -> dict[str, Any]:
    """How a job carries out a recipe, as phases in order:

      {"do": "standard", "steps": {...}, "from": kind, "export": [...]}
          MEA-Analysis's steps, starting from the Maxwell file, Nextflow's NWB
          or a Nextflow bundle (`from`); `export`: what it saves for Nextflow
          ("raw": its reading of the well; "recording", "sorting", "tidied":
          analyzer and curation, "report");
      {"do": "import", "kinds": [...]}
          Nextflow takes those (import_prepared, import_sorted,
          import_analyzed, import_reported), each on the bundle before;
      {"do": "nextflow", "stages": [...]}
          Nextflow's stages, each from the bundle before.

    Step 1 decides what Nextflow starts from (`dispatch`): its own NWB
    conversion ("nwb"), or MEA-Analysis's reading of the Maxwell file ("raw",
    read by Nextflow's SpikeInterface loader). Before a Nextflow stage that
    needs a bundle MEA Orchestration's steps have not sealed, Nextflow imports
    each missing kind from them, in order."""
    steps = recipe["steps"]
    phases: list[dict[str, Any]] = []
    kind = "nwb" if steps.get("prepare") == "nextflow" else "maxwell"
    sealed = -1                          # index in SEALED of the last bundle; -1: none yet
    for key in STEP_KEYS[1:]:
        b = block(key, steps.get(key) or "")
        if not b or not b["pipeline"]:
            continue
        if b["pipeline"] == "standard":
            if not phases or phases[-1]["do"] != "standard":
                phases.append({"do": "standard", "steps": {}, "from": kind, "export": []})
            phases[-1]["steps"][key] = b["id"]
        else:
            need = SEALED.index(NEEDS[key]) if key in NEEDS else -1
            if need > sealed:
                # MEA Orchestration made what this stage needs: Nextflow imports
                # every kind it lacks, from that phase's objects.
                kinds = list(SEALED[sealed + 1:need + 1])
                phases[-1]["export"] += [IMPORT_FROM[k] for k in kinds]
                phases.append({"do": "import", "kinds": kinds})
                sealed = need
            if not phases or phases[-1]["do"] != "nextflow":
                phases.append({"do": "nextflow", "stages": []})
            phases[-1]["stages"].append(NEXTFLOW_STAGE[key])
            if STAGE_KIND[NEXTFLOW_STAGE[key]] in SEALED:
                sealed = SEALED.index(STAGE_KIND[NEXTFLOW_STAGE[key]])
        kind = gives(b, kind)
    nextflow = any(ph["do"] != "standard" for ph in phases)
    dispatch = None
    if steps.get("prepare") == "nextflow":
        dispatch = "nwb"
    elif nextflow:
        # Nextflow starts from MEA-Analysis's reading of the well.
        dispatch = "raw"
        if phases[0]["do"] == "standard":
            phases[0]["export"].insert(0, "raw")
        else:
            phases.insert(0, {"do": "standard", "steps": {"prepare": "standard"}, "from": "maxwell",
                              "export": ["raw"]})
    stages = [st for ph in phases if ph["do"] == "nextflow" for st in ph["stages"]]
    return {"phases": phases, "convert": dispatch == "nwb", "dispatch": dispatch, "stages": stages,
            "all_stages": len(stages) == 5 and sum(ph["do"] != "standard" for ph in phases) == 1,
            "imports": [k for ph in phases if ph["do"] == "import" for k in ph["kinds"]],
            "standard": {k: v for ph in phases if ph["do"] == "standard" for k, v in ph["steps"].items()},
            "gpu": any(block(k, steps.get(k) or "") and block(k, steps[k]).get("gpu") for k in STEP_KEYS),
            "nextflow": dispatch is not None}


def summary(steps: dict[str, str]) -> str:
    """One line, e.g. "Nextflow: prepare, clean, spikes · MEA Orchestration: tidy, reports"."""
    parts: list[tuple[str, list[str]]] = []
    for s in STEPS:
        b = block(s["key"], steps.get(s["key"]) or "")
        if not b or not b["pipeline"]:
            continue
        who = "Nextflow" if b["pipeline"] == "nextflow" else "MEA Orchestration"
        word = "NWB export" if s["key"] == "export" else s["key"]
        if parts and parts[-1][0] == who:
            parts[-1][1].append(word)
        else:
            parts.append((who, [word]))
    return " · ".join(f"{who}: {', '.join(words)}" for who, words in parts)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_by  TEXT,
    created_at  TEXT NOT NULL,
    updated_by  TEXT,
    updated_at  TEXT NOT NULL
);
"""


class RecipeStore:
    """The lab's saved recipes, shared by everyone, in <work>/recipes.sqlite."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        body = json.loads(r["body"])
        out = {"id": r["id"], "name": r["name"], "steps": body["steps"], "settings": body["settings"],
               "created_by": r["created_by"], "created_at": r["created_at"],
               "updated_by": r["updated_by"], "updated_at": r["updated_at"]}
        out["folder"] = folder_name(out)
        out["summary"] = summary(out["steps"])
        return out

    def list(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM recipes ORDER BY lower(name)").fetchall()
        return [self._row(r) for r in rows]

    def get(self, recipe_id: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute("SELECT * FROM recipes WHERE id=?", (recipe_id,)).fetchone()
        return self._row(r) if r else None

    def save(self, *, name: str, steps: dict, settings: Optional[dict], by: Optional[str],
             recipe_id: Optional[str] = None, import_ready: bool = False) -> dict:
        """Add a recipe, or change one (`recipe_id`). ValueError, in words
        for the person, when it cannot run or its name is taken."""
        name = " ".join((name or "").split())
        if not name:
            raise ValueError("Please give the pipeline a name.")
        if len(name) > 60:
            raise ValueError("Please use a shorter name (60 characters at most).")
        steps = {k: str(steps.get(k) or "") for k in STEP_KEYS}
        bad = problems(steps, import_ready)
        if bad:
            raise ValueError(" ".join(bad))
        body = json.dumps({"steps": steps, "settings": clean_settings(steps, settings)})
        now = _now()
        with self._lock:
            same = self._db.execute("SELECT id FROM recipes WHERE lower(name)=lower(?) AND id<>?",
                                    (name, recipe_id or "")).fetchone()
            if same:
                raise ValueError(f"A pipeline called “{name}” already exists.")
            if recipe_id:
                cur = self._db.execute("UPDATE recipes SET name=?, body=?, updated_by=?, updated_at=? WHERE id=?",
                                       (name, body, by, now, recipe_id))
                if not cur.rowcount:
                    raise ValueError("That pipeline no longer exists.")
            else:
                recipe_id = "r" + uuid.uuid4().hex[:10]
                self._db.execute("INSERT INTO recipes(id, name, body, created_by, created_at, updated_by, updated_at) "
                                 "VALUES (?,?,?,?,?,?,?)", (recipe_id, name, body, by, now, by, now))
            self._db.commit()
        return self.get(recipe_id)

    def delete(self, recipe_id: str) -> bool:
        """Forget a recipe. Its results stay where they are."""
        with self._lock:
            cur = self._db.execute("DELETE FROM recipes WHERE id=?", (recipe_id,))
            self._db.commit()
        return bool(cur.rowcount)


def snapshot(recipe: dict) -> dict:
    """What a run keeps of its recipe: the recipe can change later, the run
    goes on with what it was when the date was queued."""
    keep = ("id", "name", "steps", "settings", "folder", "summary")
    return copy.deepcopy({k: recipe[k] for k in keep if k in recipe})
